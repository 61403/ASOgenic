from types import SimpleNamespace

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import app_events


class Client:
    def __init__(self):
        self.events = [{"id": "event1", "type": "appEvents", "attributes": {
            "eventState": "DRAFT", "referenceName": "Original", "badge": None}}]
        self.localizations = [{"id": "loc1", "type": "appEventLocalizations", "attributes": {
            "locale": "en-US", "name": "Old", "shortDescription": None}}]
        self.writes = []

    def find_app_by_bundle_id(self, bundle_id):
        assert bundle_id == "com.example.app"
        return SimpleNamespace(id="123")

    def list_resource(self, path, *, params):
        if path == "/v1/apps/123/appEvents":
            return self.events
        assert path == "/v1/appEvents/event1/localizations"
        return self.localizations

    def create_resource(self, resource, *, attributes, relationships):
        self.writes.append(("create", resource, attributes, relationships))
        return {"data": {"type": resource, "id": "new1", "attributes": attributes}}

    def update_resource(self, resource, resource_id, *, attributes):
        self.writes.append(("update", resource, resource_id, attributes))
        return {"data": {"type": resource, "id": resource_id, "attributes": attributes}}


@pytest.fixture
def client(monkeypatch):
    c = Client()
    monkeypatch.setattr(context, "get_asc_client", lambda: c)
    return c


def test_list_events_and_localizations_verify_parent(client):
    assert app_events.list_events(app_id="com.example.app")["events"][0]["id"] == "event1"
    assert app_events.list_localizations(app_id="com.example.app", event_id="event1")["localizations"][0]["id"] == "loc1"
    with pytest.raises(ASOgenicError):
        app_events.list_localizations(app_id="com.example.app", event_id="other")


def test_create_event_confirmed_and_app_scoped(client):
    attrs = {"referenceName": "New", "badge": "CHALLENGE", "territorySchedules": [
        {"territories": ["USA"], "eventStart": "2026-01-01T10:00:00Z", "eventEnd": "2026-01-02T10:00:00Z"}]}
    result = app_events.create_event(app_id="com.example.app", attributes=attrs, confirm=True)
    assert result["event"]["id"] == "new1"
    assert client.writes == [("create", "appEvents", attrs, {"app": {"data": {"type": "apps", "id": "123"}}})]


@pytest.mark.parametrize("attrs", [{"eventState": "PUBLISHED"}, {"referenceName": ""},
                                    {"referenceName": "a", "badge": "BAD"},
                                    {"referenceName": "a", "territorySchedules": [{"eventStart": "2026-01-01"}]}])
def test_invalid_creation_and_missing_confirmation_do_not_write(client, attrs):
    with pytest.raises(ASOgenicError):
        app_events.create_event(app_id="com.example.app", attributes=attrs, confirm=True)
    with pytest.raises(ASOgenicError):
        app_events.create_event(app_id="com.example.app", attributes={"referenceName": "a"}, confirm=False)
    assert client.writes == []


def test_event_update_requires_current_draft_and_matching_expected_values(client):
    kwargs = {"app_id": "com.example.app", "event_id": "event1", "attributes": {"referenceName": "Next"},
              "expected_attributes": {"referenceName": "Original"}, "confirm": True}
    assert app_events.update_event(**kwargs)["event"]["id"] == "event1"
    assert client.writes[-1] == ("update", "appEvents", "event1", {"referenceName": "Next"})
    client.writes.clear()
    client.events[0]["attributes"]["referenceName"] = "Changed"
    with pytest.raises(ASOgenicError):
        app_events.update_event(**kwargs)
    client.events[0]["attributes"]["eventState"] = "PUBLISHED"
    with pytest.raises(ASOgenicError):
        app_events.update_event(**kwargs)
    assert client.writes == []


def test_localization_create_update_and_conflicts(client):
    args = {"app_id": "com.example.app", "event_id": "event1", "attributes": {"name": "New"}, "confirm": True}
    result = app_events.set_localization(**args, locale="fr-FR", expected_attributes=None)
    assert result["action"] == "created"
    assert client.writes[-1] == ("create", "appEventLocalizations", {"locale": "fr-FR", "name": "New"},
                                 {"appEvent": {"data": {"type": "appEvents", "id": "event1"}}})
    result = app_events.set_localization(**args, locale="en-US", expected_attributes={"name": "Old"})
    assert result["action"] == "updated"
    client.writes.clear()
    for locale, expected in [("en-US", None), ("fr-FR", {"name": "Old"}), ("en-US", {"name": "stale"})]:
        with pytest.raises(ASOgenicError):
            app_events.set_localization(**args, locale=locale, expected_attributes=expected)
    assert client.writes == []


def test_write_response_id_must_match_and_unknown_current_values_are_not_null(client):
    original = client.update_resource
    client.update_resource = lambda resource, resource_id, *, attributes: {"data": {"type": resource, "id": "wrong"}}
    with pytest.raises(ASOgenicError):
        app_events.update_event(app_id="com.example.app", event_id="event1", attributes={"badge": "CHALLENGE"},
                                expected_attributes={"badge": None}, confirm=True)
    client.update_resource = original
    del client.events[0]["attributes"]["badge"]
    with pytest.raises(ASOgenicError):
        app_events.update_event(app_id="com.example.app", event_id="event1", attributes={"badge": "CHALLENGE"},
                                expected_attributes={"badge": None}, confirm=True)
    assert not client.writes


def test_event_http_requests_use_apple_json_api_and_checked_parent(monkeypatch):
    import json
    from unittest.mock import Mock

    import httpx

    from asogenic.services.asc_client import ASCClient

    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/v1/apps":
            return httpx.Response(200, json={"data": [{"id": "123", "attributes": {
                "bundleId": "com.example.app", "name": "Example", "primaryLocale": "en-US"}}]})
        if request.method == "GET":
            assert request.url.path == "/v1/apps/123/appEvents"
            return httpx.Response(200, json={"data": [{"type": "appEvents", "id": "event1",
                                                        "attributes": {"eventState": "DRAFT", "badge": None}}]})
        assert request.method == "PATCH" and request.url.path == "/v1/appEvents/event1"
        assert json.loads(request.content) == {"data": {"type": "appEvents", "id": "event1",
                                                         "attributes": {"badge": "CHALLENGE"}}}
        return httpx.Response(200, json={"data": {"type": "appEvents", "id": "event1", "attributes": {
            "eventState": "DRAFT", "badge": "CHALLENGE"}}})

    cache = Mock()
    cache.get_token.return_value = "test-token"
    throttler = Mock()
    throttler.current_requests_per_minute = 30
    client = ASCClient(cache, transport=httpx.MockTransport(handler), throttler=throttler)
    monkeypatch.setattr(context, "get_asc_client", lambda: client)
    try:
        result = app_events.update_event(app_id="com.example.app", event_id="event1",
            attributes={"badge": "CHALLENGE"}, expected_attributes={"badge": None}, confirm=True)
        assert result["event"]["attributes"]["badge"] == "CHALLENGE"
        assert [r.method for r in requests] == ["GET", "GET", "PATCH"]
    finally:
        client.close()

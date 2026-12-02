from types import SimpleNamespace

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import app_tags


class Client:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def find_app_by_bundle_id(self, bundle_id):
        assert bundle_id == "com.example.app"
        return SimpleNamespace(id="123")

    def list_resource(self, path, *, params):
        self.calls.append((path, params))
        return self.rows


def test_tags_are_app_scoped_and_do_not_request_deprecated_territories(monkeypatch):
    client = Client([{"type": "appTags", "id": "tag1", "attributes": {
        "name": "Sleep", "visibleInAppStore": False}}, {"type": "appTags", "id": "tag2"}])
    monkeypatch.setattr(context, "get_asc_client", lambda: client)
    result = app_tags.list_app_tags(app_id="com.example.app")
    assert client.calls == [("/v1/apps/123/appTags", {"fields[appTags]": "name,visibleInAppStore"})]
    assert result["tags"] == [{"id": "tag1", "name": "Sleep", "visible_in_app_store": False},
                              {"id": "tag2", "name": None, "visible_in_app_store": None}]
    assert "deprecated" in result["territory_note"]


def test_malformed_tag_resources_are_not_reported_as_empty(monkeypatch):
    monkeypatch.setattr(context, "get_asc_client", lambda: Client([{"id": "tag1", "type": "wrong"}]))
    with pytest.raises(ASOgenicError):
        app_tags.list_app_tags(app_id="com.example.app")


def test_visibility_update_checks_app_membership_and_expected_state(monkeypatch):
    class UpdatingClient(Client):
        def __init__(self):
            super().__init__([{"type": "appTags", "id": "tag1", "attributes": {
                "name": "Sleep", "visibleInAppStore": True}}])
            self.writes = []

        def update_resource(self, resource, resource_id, *, attributes):
            self.writes.append((resource, resource_id, attributes))
            return {"data": {"type": resource, "id": resource_id, "attributes": attributes}}

    client = UpdatingClient()
    monkeypatch.setattr(context, "get_asc_client", lambda: client)
    args = {"app_id": "com.example.app", "tag_id": "tag1", "visible": False,
            "expected_visible": True, "confirm": True}
    assert app_tags.set_tag_visibility(**args)["apple_returned_visible"] is False
    assert client.writes == [("appTags", "tag1", {"visibleInAppStore": False})]
    client.writes.clear()
    for overrides in ({"confirm": False}, {"expected_visible": False}, {"tag_id": "other"}):
        with pytest.raises(ASOgenicError):
            app_tags.set_tag_visibility(**{**args, **overrides})
    assert client.writes == []
    assert app_tags.set_tag_visibility(**{**args, "visible": True})["result"] == "unchanged"
    assert client.writes == []


@pytest.mark.parametrize("returned,expected", [(False, "updated"), (True, "mismatch"), (None, "unverified")])
def test_tag_write_result_reflects_apple_response(monkeypatch, returned, expected):
    class UpdatingClient(Client):
        def update_resource(self, resource, resource_id, *, attributes):
            attrs = {} if returned is None else {"visibleInAppStore": returned}
            return {"data": {"type": resource, "id": resource_id, "attributes": attrs}}

    client = UpdatingClient([{"type": "appTags", "id": "tag1", "attributes": {"visibleInAppStore": True}}])
    monkeypatch.setattr(context, "get_asc_client", lambda: client)
    assert app_tags.set_tag_visibility(app_id="com.example.app", tag_id="tag1", visible=False,
                                       expected_visible=True, confirm=True)["result"] == expected

"""App-scoped in-app event and draft-localization operations.

Apple API: https://developer.apple.com/documentation/appstoreconnectapi/app-events
A fresh read narrows accidental overwrites, but Apple offers no atomic compare-and-swap.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error
from asogenic.tools import analytics

_EVENT_FIELDS = {"referenceName", "badge", "deepLink", "purchaseRequirement", "primaryLocale", "priority", "purpose", "territorySchedules"}
_LOCAL_FIELDS = {"name", "shortDescription", "longDescription"}
_ENUMS = {
    "badge": {"LIVE_EVENT", "PREMIERE", "CHALLENGE", "COMPETITION", "NEW_SEASON", "MAJOR_UPDATE", "SPECIAL_EVENT"},
    "priority": {"HIGH", "NORMAL"},
    "purchaseRequirement": {"NO_COST_ASSOCIATED", "IN_APP_PURCHASE"},
    "purpose": {"APPROPRIATE_FOR_ALL_USERS", "ATTRACT_NEW_USERS", "KEEP_ACTIVE_USERS_INFORMED", "BRING_BACK_LAPSED_USERS"},
}


def _attributes(value: dict[str, Any], *, local: bool = False, create: bool = False) -> dict[str, Any]:
    fields = _LOCAL_FIELDS if local else _EVENT_FIELDS
    if not isinstance(value, dict) or not value or set(value) - fields:
        raise validation_error("provide supported attributes only", field_name="attributes")
    if create and not local and "referenceName" not in value:
        raise validation_error("referenceName is required", field_name="attributes")
    for key, item in value.items():
        if key == "territorySchedules":
            if item is not None:
                _schedules(item)
        elif item is not None and (not isinstance(item, str) or not item.strip() or len(item) > 4000):
            raise validation_error(f"{key} must be a non-empty string or null", field_name="attributes")
        if key == "referenceName" and (item is None or len(item) > 64):
            raise validation_error("referenceName must contain 1–64 characters", field_name="attributes")
        if key in _ENUMS and item is not None and item not in _ENUMS[key]:
            raise validation_error(f"unsupported {key}", field_name="attributes")
    return dict(value)


def _schedules(value: Any) -> None:
    if not isinstance(value, list) or len(value) > 200:
        raise validation_error("territorySchedules must be an array of at most 200 schedules", field_name="attributes")
    for row in value:
        if not isinstance(row, dict) or set(row) - {"territories", "publishStart", "eventStart", "eventEnd"}:
            raise validation_error("invalid territory schedule", field_name="attributes")
        if "territories" in row and (not isinstance(row["territories"], list) or
                any(not isinstance(t, str) or not t or len(t) > 16 for t in row["territories"])):
            raise validation_error("invalid schedule territories", field_name="attributes")
        for key in ("publishStart", "eventStart", "eventEnd"):
            if key in row:
                try:
                    parsed = datetime.fromisoformat(row[key])
                    if parsed.tzinfo is None or parsed.utcoffset() is None:
                        raise ValueError
                except (AttributeError, TypeError, ValueError):
                    raise validation_error("schedule dates must include a timezone", field_name="attributes") from None


def _events(client: Any, app_id: str) -> list[dict[str, Any]]:
    resolved = analytics._app_id(client, app_id)
    return analytics._list(client, f"/v1/apps/{resolved}/appEvents", "appEvents")


def _event(client: Any, app_id: str, event_id: str, *, draft: bool = False) -> dict[str, Any]:
    row = analytics._require_child(_events(client, app_id), event_id, "event_id")
    if draft and analytics._attrs(row).get("eventState") != "DRAFT":
        raise asc_state_error("event must currently be a draft", code="INVALID_STATE")
    return row


def _localizations(client: Any, event_id: str) -> list[dict[str, Any]]:
    return analytics._list(client, f"/v1/appEvents/{event_id}/localizations", "appEventLocalizations")


def _result(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "attributes": analytics._attrs(row)}


def _response(response: Any, resource: str, expected_id: str | None = None) -> dict[str, Any]:
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or data.get("type") != resource or not isinstance(data.get("id"), str):
        raise asc_state_error("Apple returned a malformed write response; verify current state before retrying", code="MALFORMED_RESPONSE")
    analytics._validate_id(data["id"], "id")
    if expected_id is not None and data["id"] != expected_id:
        raise asc_state_error("Apple returned an unexpected resource; verify current state before retrying", code="MALFORMED_RESPONSE")
    return _result(data)


def list_events(*, app_id: str) -> dict[str, Any]:
    return {"app_id": app_id, "events": [_result(row) for row in _events(context.get_asc_client(), app_id)]}


def list_localizations(*, app_id: str, event_id: str) -> dict[str, Any]:
    client = context.get_asc_client()
    _event(client, app_id, event_id)
    return {"app_id": app_id, "event_id": event_id,
            "localizations": [_result(row) for row in _localizations(client, event_id)]}


def create_event(*, app_id: str, attributes: dict[str, Any], confirm: bool) -> dict[str, Any]:
    if confirm is not True:
        raise validation_error("explicit confirmation is required", field_name="confirm")
    attrs = _attributes(attributes, create=True)
    client = context.get_asc_client()
    resolved = analytics._app_id(client, app_id)
    response = client.create_resource("appEvents", attributes=attrs,
        relationships={"app": {"data": {"type": "apps", "id": resolved}}})
    return {"app_id": app_id, "event": _response(response, "appEvents"),
            "note": "Creation does not submit for review. If the request outcome is uncertain, inspect events before retrying."}


def update_event(*, app_id: str, event_id: str, attributes: dict[str, Any],
                 expected_attributes: dict[str, Any], confirm: bool) -> dict[str, Any]:
    if confirm is not True:
        raise validation_error("explicit confirmation is required", field_name="confirm")
    attrs = _attributes(attributes)
    if not isinstance(expected_attributes, dict) or set(expected_attributes) != set(attrs):
        raise validation_error("expected_attributes must contain exactly the changed fields", field_name="expected_attributes")
    client = context.get_asc_client()
    current = analytics._attrs(_event(client, app_id, event_id, draft=True))
    if any(key not in current or current[key] != expected_attributes[key] for key in attrs):
        raise asc_state_error("event changed or current values are unavailable; refresh before updating", code="CONFLICT")
    response = client.update_resource("appEvents", event_id, attributes=attrs)
    return {"app_id": app_id, "event": _response(response, "appEvents", event_id),
            "note": "Apple has no atomic compare-and-swap; changes may race the last read."}


def set_localization(*, app_id: str, event_id: str, locale: str, attributes: dict[str, Any],
                     expected_attributes: dict[str, Any] | None, confirm: bool) -> dict[str, Any]:
    if confirm is not True:
        raise validation_error("explicit confirmation is required", field_name="confirm")
    if not isinstance(locale, str) or not locale.strip() or len(locale) > 35:
        raise validation_error("invalid locale", field_name="locale")
    attrs = _attributes(attributes, local=True)
    if expected_attributes is not None and (not isinstance(expected_attributes, dict) or set(expected_attributes) != set(attrs)):
        raise validation_error("expected_attributes must contain exactly the changed fields, or null for a new locale", field_name="expected_attributes")
    client = context.get_asc_client()
    _event(client, app_id, event_id, draft=True)
    matches = [row for row in _localizations(client, event_id) if analytics._attrs(row).get("locale") == locale]
    if len(matches) > 1:
        raise asc_state_error("multiple localizations have this locale", code="CONFLICT")
    if not matches and expected_attributes is None:
        response = client.create_resource("appEventLocalizations", attributes={"locale": locale, **attrs},
            relationships={"appEvent": {"data": {"type": "appEvents", "id": event_id}}})
        action = "created"
    elif len(matches) == 1 and expected_attributes is not None:
        current = analytics._attrs(matches[0])
        if any(key not in current or current[key] != expected_attributes[key] for key in attrs):
            raise asc_state_error("localization changed or current values are unavailable", code="CONFLICT")
        response = client.update_resource("appEventLocalizations", matches[0]["id"], attributes=attrs)
        action = "updated"
    else:
        raise asc_state_error("localization existence changed; refresh before writing", code="CONFLICT")
    return {"app_id": app_id, "event_id": event_id, "action": action,
            "localization": _response(response, "appEventLocalizations", matches[0]["id"] if action == "updated" else None),
            "note": "Apple has no atomic compare-and-swap; inspect current state after uncertain outcomes."}

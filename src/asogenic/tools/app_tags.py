"""App-scoped inventory of Apple-generated App Store tags."""

from __future__ import annotations

from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error
from asogenic.tools import analytics


def list_app_tags(*, app_id: str) -> dict[str, Any]:
    client = context.get_asc_client()
    resolved = analytics._app_id(client, app_id)
    rows = analytics._list(client, f"/v1/apps/{resolved}/appTags", "appTags",
                           params={"fields[appTags]": "name,visibleInAppStore"})
    return {"app_id": app_id, "source": "app_store_connect", "tags": [
        {"id": row["id"], "name": analytics._attrs(row).get("name"),
         "visible_in_app_store": analytics._attrs(row).get("visibleInAppStore")}
        for row in rows],
        "territory_note": "Apple's app-tag territory relationships are deprecated; no per-tag territory is inferred."}


def set_tag_visibility(*, app_id: str, tag_id: str, visible: bool, expected_visible: bool,
                       confirm: bool) -> dict[str, Any]:
    if confirm is not True:
        raise validation_error("explicit confirmation is required", field_name="confirm")
    if not isinstance(visible, bool) or not isinstance(expected_visible, bool):
        raise validation_error("visibility values must be boolean", field_name="visible")
    client = context.get_asc_client()
    resolved = analytics._app_id(client, app_id)
    rows = analytics._list(client, f"/v1/apps/{resolved}/appTags", "appTags",
                           params={"fields[appTags]": "name,visibleInAppStore"})
    tag = analytics._require_child(rows, tag_id, "tag_id")
    current = analytics._attrs(tag).get("visibleInAppStore")
    if not isinstance(current, bool) or current is not expected_visible:
        raise asc_state_error("tag visibility changed or is unavailable; refresh before updating", code="CONFLICT")
    if current is visible:
        return {"app_id": app_id, "tag_id": tag_id, "result": "unchanged", "visible": current}
    response = client.update_resource("appTags", tag_id, attributes={"visibleInAppStore": visible})
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or data.get("type") != "appTags" or data.get("id") != tag_id:
        raise asc_state_error("Apple returned an unexpected tag; verify current state before retrying", code="MALFORMED_RESPONSE")
    returned = analytics._attrs(data).get("visibleInAppStore")
    result = "updated" if returned is visible else "unverified" if not isinstance(returned, bool) else "mismatch"
    return {"app_id": app_id, "tag_id": tag_id, "result": result, "requested_visible": visible,
            "apple_returned_visible": returned if isinstance(returned, bool) else None,
            "note": "Apple has no atomic compare-and-swap; inspect current state after an uncertain outcome."}

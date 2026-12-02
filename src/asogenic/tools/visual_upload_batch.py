"""Reviewable image upload batch plans without retaining image bytes or local paths."""
from __future__ import annotations

import re
from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error
from asogenic.tools.image_validation import inspect_image
from asogenic.tools.visual_plan import _compatible_specs, _spec_matches

_ID = re.compile(r"[A-Za-z0-9_-]{1,255}\Z")


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise validation_error("invalid resource identifier", field_name=field)
    return value


def _library(client: Any, app_id: str, platform: str) -> tuple[str, str, str | None]:
    resolved = client.resolve_app(app_id, platform=platform)
    app_resource_id = _id(resolved.app_id, "app_id")
    record = client.get_resource(f"/v1/apps/{app_resource_id}/assetLibrary").get("data")
    if not isinstance(record, dict) or record.get("type") != "appAssetLibraries":
        raise asc_state_error("Apple did not return the app's asset library", code="MALFORMED_RESPONSE")
    return app_resource_id, _id(record.get("id"), "library_id"), resolved.version_id


def prepare_visual_upload_batch(*, app_id: str, platform: str, images: list[dict[str, Any]],
                                confirm: bool, retention_days: int = 90) -> dict[str, Any]:
    """Inspect each proposed source and save hashes and spec evidence, never source bytes."""
    if not confirm:
        raise validation_error("explicit confirmation is required to save an upload plan", field_name="confirm")
    if not isinstance(images, list) or not 1 <= len(images) <= 20:
        raise validation_error("images must contain 1 to 20 entries", field_name="images")
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not 1 <= retention_days <= 365:
        raise validation_error("retention_days must be between 1 and 365", field_name="retention_days")
    client = context.get_asc_client()
    resolved_app_id, library_id, version_id = _library(client, app_id, platform)
    reference = client.get_resource("/v1/appAssetLibraryRefData")
    entries = []
    seen: set[str] = set()
    for entry in images:
        if not isinstance(entry, dict) or set(entry) - {"id", "file_name", "placement_group", "image_base64", "image_path"}:
            raise validation_error("image entry contains unsupported fields", field_name="images")
        identifier = _id(entry.get("id"), "id")
        if identifier in seen:
            raise validation_error("image IDs must be unique", field_name="images")
        seen.add(identifier)
        name, group = entry.get("file_name"), _id(entry.get("placement_group"), "placement_group")
        if not isinstance(name, str) or not name or len(name) > 255 or "/" in name or "\\" in name:
            raise validation_error("file_name must be a bounded file name", field_name="file_name")
        for source in ("image_base64", "image_path"):
            if entry.get(source) is not None and not isinstance(entry[source], str):
                raise validation_error("image source must be text", field_name=source)
        details = inspect_image(file_name=name, image_base64=entry.get("image_base64"), image_path=entry.get("image_path"))
        if details.get("exif_orientation") not in (None, 1):
            raise validation_error("normalize non-default image orientation before planning", field_name="images")
        specs = _compatible_specs(reference, "APP_SCREENSHOT", group, "APP_SCREENSHOTS_AND_PREVIEWS")
        matching = [spec.get("specId") for spec in specs if _spec_matches(spec, details, name) is True
                    and isinstance(spec.get("specId"), str)]
        if not matching:
            raise asc_state_error("image does not match a verified Apple screenshot specification", code="SPEC_UNVERIFIED",
                                  detail={"id": identifier, "placement_group": group})
        entries.append({"id": identifier, "file_name": name, "placement_group": group,
                        "image": details, "matching_spec_ids": matching})
    plan = {"kind": "visual_upload_batch_plan", "schema_version": 1, "revision": 0, "progress": None,
            "app_id": app_id, "platform": platform, "resolved_app_id": resolved_app_id, "version_id": version_id,
            "library_id": library_id, "images": entries}
    plan_id = context.get_snapshot_store().create(plan, retention_days=retention_days)
    return {"plan_id": plan_id, "plan": plan, "apple_writes": False, "human_review_required": True,
            "note": "Image bytes and local paths are not saved. Supply the same source again when uploading; it must match the saved SHA-256."}


def _load_upload(store: Any, plan_id: str) -> dict[str, Any]:
    plan = store.load(plan_id)
    if not isinstance(plan, dict) or plan.get("kind") != "visual_upload_batch_plan" or plan.get("schema_version") != 1:
        raise asc_state_error("visual upload plan not found or expired", code="NOT_FOUND")
    revision = plan.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise asc_state_error("visual upload plan has invalid progress", code="MALFORMED_RESPONSE")
    return plan


def _save_upload(store: Any, plan_id: str, plan: dict[str, Any], progress: dict[str, Any]) -> dict[str, Any]:
    import copy
    updated = copy.deepcopy(plan)
    updated["revision"] = plan["revision"] + 1
    updated["progress"] = progress
    if not store.compare_and_swap(plan_id, plan["revision"], updated):
        raise asc_state_error("visual upload plan changed concurrently; reload before continuing", code="BATCH_CONFLICT")
    return updated


def _upload_library(client: Any, plan: dict[str, Any]) -> None:
    app, library, _version = _library(client, plan["app_id"], plan["platform"])
    if app != plan["resolved_app_id"] or library != plan["library_id"]:
        raise asc_state_error("app or asset library changed since the upload plan", code="BATCH_CONFLICT")


def _asset_details(client: Any, plan: dict[str, Any], asset_id: str, image: dict[str, Any]) -> dict[str, Any]:
    _id(asset_id, "asset_id")
    images = client.list_resource(f"/v1/appAssetLibraries/{plan['library_id']}/images", params={})
    if not isinstance(images, list) or not any(isinstance(row, dict) and row.get("type") == "appAssetLibraryImages"
                                               and row.get("id") == asset_id for row in images):
        raise asc_state_error("reserved image is not visible in the selected app's library", code="ASSET_UNVERIFIED")
    record = client.get_resource(f"/v1/appAssetLibraryImages/{asset_id}").get("data")
    if (not isinstance(record, dict) or record.get("type") != "appAssetLibraryImages" or record.get("id") != asset_id
        or not isinstance(record.get("attributes"), dict)):
        raise asc_state_error("Apple returned malformed image details", code="MALFORMED_RESPONSE")
    attrs: dict[str, Any] = record["attributes"]
    if (attrs.get("fileName") != image["file_name"] or attrs.get("fileSize") != image["image"]["bytes"]
        or attrs.get("category") != "APP_SCREENSHOTS_AND_PREVIEWS"):
        raise asc_state_error("reserved image metadata does not match the planned image", code="BATCH_CONFLICT")
    return attrs


def _claim_upload(store: Any, plan_id: str, plan: dict[str, Any], progress: dict[str, Any],
                  phase: str, *, asset_id: str | None = None) -> dict[str, Any]:
    import time
    progress["pending"] = {"phase": phase, "image_index": progress["index"], "asset_id": asset_id,
                           "started_at_unix": int(time.time())}
    progress.setdefault("events", []).append({"image_index": progress["index"], "phase": phase, "result": "started"})
    return _save_upload(store, plan_id, plan, progress)


def _still_claimed(store: Any, plan_id: str, claimed: dict[str, Any], progress: dict[str, Any]) -> bool:
    latest = _load_upload(store, plan_id)
    return bool(latest["revision"] == claimed["revision"] and (latest.get("progress") or {}).get("pending") == progress["pending"])


def _check_current_spec(client: Any, image: dict[str, Any], inspected: dict[str, Any]) -> None:
    reference = client.get_resource("/v1/appAssetLibraryRefData")
    specs = _compatible_specs(reference, "APP_SCREENSHOT", image["placement_group"], "APP_SCREENSHOTS_AND_PREVIEWS")
    matching = [spec["specId"] for spec in specs if isinstance(spec.get("specId"), str)
                and _spec_matches(spec, inspected, image["file_name"]) is True]
    if not set(image["matching_spec_ids"]).intersection(matching):
        raise asc_state_error("Apple screenshot specifications changed since upload preparation", code="BATCH_CONFLICT")


def advance_visual_upload_batch(*, plan_id: str, confirm: bool, image_base64: str | None = None,
                                image_path: str | None = None) -> dict[str, Any]:
    """Advance one reserve, upload, commit, or processing check; preserve unknown outcomes."""
    import copy

    from asogenic.tools.image_validation import validated_image
    from asogenic.tools.media_io import BinarySource, _validate_upload_operations, upload_operations

    if not confirm:
        raise validation_error("explicit confirmation is required to advance an upload batch", field_name="confirm")
    store = context.get_snapshot_store()
    plan = _load_upload(store, plan_id)
    progress = copy.deepcopy(plan.get("progress")) or {"index": 0, "pending": None, "results": [], "complete": False}
    if progress.get("complete"):
        return {"plan_id": plan_id, "status": "complete", "progress": progress}
    index = progress.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(plan["images"]):
        raise asc_state_error("visual upload plan has invalid progress", code="MALFORMED_RESPONSE")
    image = plan["images"][index]
    client = context.get_asc_client()
    _upload_library(client, plan)
    pending = progress.get("pending")
    phase = pending.get("phase") if isinstance(pending, dict) else None
    if pending is not None and (not isinstance(pending, dict) or pending.get("image_index") != index):
        raise asc_state_error("visual upload plan has invalid pending state", code="MALFORMED_RESPONSE")
    if phase == "reserve_uncertain":
        return {"plan_id": plan_id, "status": "pending_unverified", "progress": progress,
                "note": "Reservation outcome is unknown; do not reserve another image without reconciliation."}
    if phase in {"upload_uncertain", "commit_uncertain", "processing", "reserved", "uploaded"}:
        assert isinstance(pending, dict)
        asset_id = _id(pending.get("asset_id"), "asset_id")
        attrs = _asset_details(client, plan, asset_id, image)
        state = attrs.get("state")
        if not isinstance(state, str):
            raise asc_state_error("Apple returned an invalid image processing state", code="MALFORMED_RESPONSE")
        if state in {"FAILED", "REJECTED", "ARCHIVED"}:
            return {"plan_id": plan_id, "status": "processing_failed", "asset_id": asset_id,
                    "state": state, "progress": progress}
        if phase in {"commit_uncertain", "processing"}:
            if state in {"UPLOAD_COMPLETE", "PREPARE_FOR_SUBMISSION", "READY_FOR_REVIEW", "WAITING_FOR_REVIEW", "IN_REVIEW", "ACCEPTED", "APPROVED"}:
                if state == "UPLOAD_COMPLETE":
                    return {"plan_id": plan_id, "status": "processing", "asset_id": asset_id, "progress": progress}
                asset_image = attrs.get("imageAsset")
                if (attrs.get("specId") not in image["matching_spec_ids"] or not isinstance(asset_image, dict)
                    or asset_image.get("width") != image["image"]["width"] or asset_image.get("height") != image["image"]["height"]):
                    raise asc_state_error("Apple processed image does not match the approved spec and dimensions", code="ASSET_UNVERIFIED")
                progress["results"].append({"image_id": image["id"], "asset_id": asset_id, "state": state,
                                            "source_sha256": image["image"]["sha256"], "apple_original_hash_verified": False})
                progress.setdefault("events", []).append({"image_index": index, "phase": "processing", "result": "verified", "asset_id": asset_id})
                progress["index"] += 1
                progress["pending"] = None
                progress["complete"] = progress["index"] == len(plan["images"])
                saved = _save_upload(store, plan_id, plan, progress)
                return {"plan_id": plan_id, "status": "complete" if progress["complete"] else "advanced",
                        "revision": saved["revision"], "progress": progress,
                        "note": "Apple does not expose the original uploaded SHA-256 for independent verification."}
            return {"plan_id": plan_id, "status": "pending_unverified", "asset_id": asset_id,
                    "state": state, "progress": progress, "note": "The commit result is not yet visible; do not retry blindly."}
        if phase == "upload_uncertain":
            return {"plan_id": plan_id, "status": "pending_unverified", "asset_id": asset_id,
                    "state": state, "progress": progress, "note": "Upload outcome is unknown; do not commit or retry blindly."}
        if state != "AWAITING_UPLOAD":
            raise asc_state_error("reserved image is not awaiting upload", code="BATCH_CONFLICT")
        if phase == "uploaded":
            _check_current_spec(client, image, image["image"])
            claimed = _claim_upload(store, plan_id, plan, progress, "commit_uncertain", asset_id=asset_id)
            if not _still_claimed(store, plan_id, claimed, progress):
                return {"plan_id": plan_id, "status": "superseded"}
            try:
                client.update_resource("appAssetLibraryImages", asset_id, attributes={"uploaded": True})
            except Exception:  # noqa: BLE001 - preserve pending commit after any unknown result
                return {"plan_id": plan_id, "status": "pending_unverified", "asset_id": asset_id, "progress": progress}
            progress["pending"]["phase"] = "processing"
            progress.setdefault("events", []).append({"image_index": index, "phase": "commit", "result": "submitted", "asset_id": asset_id})
            saved = _save_upload(store, plan_id, claimed, progress)
            return {"plan_id": plan_id, "status": "processing", "asset_id": asset_id, "revision": saved["revision"], "progress": progress}
        operations = attrs.get("uploadOperations")
        if not isinstance(operations, list):
            raise asc_state_error("Apple did not provide fresh upload operations", code="UPLOAD_UNAVAILABLE")
    elif phase is not None:
        raise asc_state_error("visual upload plan has an unknown pending phase", code="MALFORMED_RESPONSE")
    else:
        asset_id = None
        operations = None
    source = BinarySource.from_inputs(base64_value=image_base64, file_path=image_path, field_name="image")
    with validated_image(source, file_name=image["file_name"], expected_sha256=image["image"]["sha256"]) as (frozen, inspected):
        _check_current_spec(client, image, inspected)
        if phase == "reserved":
            assert operations is not None
            _validate_upload_operations(frozen, operations)
            claimed = _claim_upload(store, plan_id, plan, progress, "upload_uncertain", asset_id=asset_id)
            if not _still_claimed(store, plan_id, claimed, progress):
                return {"plan_id": plan_id, "status": "superseded"}
            try:
                upload_operations(frozen, operations)
            except Exception:  # noqa: BLE001 - preserve uncertainty, never leak signed upload URLs
                return {"plan_id": plan_id, "status": "pending_unverified", "asset_id": asset_id, "progress": progress}
            progress["pending"]["phase"] = "uploaded"
            progress.setdefault("events", []).append({"image_index": index, "phase": "upload", "result": "submitted", "asset_id": asset_id})
            saved = _save_upload(store, plan_id, claimed, progress)
            return {"plan_id": plan_id, "status": "uploaded", "asset_id": asset_id, "revision": saved["revision"], "progress": progress}
        claimed = _claim_upload(store, plan_id, plan, progress, "reserve_uncertain")
        if not _still_claimed(store, plan_id, claimed, progress):
            return {"plan_id": plan_id, "status": "superseded"}
        try:
            response = client.create_resource("appAssetLibraryImages", attributes={"fileName": image["file_name"],
                "fileSize": frozen.size, "category": "APP_SCREENSHOTS_AND_PREVIEWS"}, relationships={
                    "assetLibrary": {"data": {"type": "appAssetLibraries", "id": plan["library_id"]}}})
            data = response.get("data")
            if not isinstance(data, dict) or data.get("type") != "appAssetLibraryImages":
                raise ValueError("malformed reservation")
            asset_id = _id(data.get("id"), "asset_id")
        except Exception:  # noqa: BLE001 - reservation may have succeeded despite a failed response
            return {"plan_id": plan_id, "status": "pending_unverified", "progress": progress,
                    "note": "Reservation outcome is unknown; do not reserve again blindly."}
        progress["pending"]["phase"] = "reserved"
        progress["pending"]["asset_id"] = asset_id
        progress.setdefault("events", []).append({"image_index": index, "phase": "reservation", "result": "created", "asset_id": asset_id})
        saved = _save_upload(store, plan_id, claimed, progress)
        return {"plan_id": plan_id, "status": "reserved", "asset_id": asset_id,
                "revision": saved["revision"], "progress": progress}


def resolve_visual_upload_pending(*, plan_id: str, action: str, confirm: bool,
                                  acknowledge_late_write: bool, asset_id: str | None = None) -> dict[str, Any]:
    """Explicitly recover an unresolved reservation, transfer, or commit without writing to Apple."""
    import copy
    import time

    if not confirm:
        raise validation_error("explicit confirmation is required to resolve an upload", field_name="confirm")
    if not acknowledge_late_write:
        raise validation_error("acknowledge that an earlier Apple request may still complete later", field_name="acknowledge_late_write")
    if action not in {"retry", "attach_reservation"}:
        raise validation_error("action must be retry or attach_reservation", field_name="action")
    store = context.get_snapshot_store()
    plan = _load_upload(store, plan_id)
    progress = copy.deepcopy(plan.get("progress"))
    if not isinstance(progress, dict) or not isinstance(progress.get("pending"), dict):
        raise asc_state_error("visual upload plan has no pending action", code="NOT_FOUND")
    pending = progress["pending"]
    phase = pending.get("phase")
    if phase not in {"reserve_uncertain", "upload_uncertain", "commit_uncertain"}:
        raise asc_state_error("this upload phase does not require uncertain-action recovery", code="BATCH_CONFLICT")
    started = pending.get("started_at_unix")
    if not isinstance(started, int) or isinstance(started, bool):
        raise asc_state_error("pending upload has no reliable start time", code="BATCH_PENDING_UNVERIFIED")
    wait = 300 - (int(time.time()) - started)
    if wait > 0:
        raise asc_state_error("the previous upload request may still be in flight", code="BATCH_PENDING_RECENT",
                              detail={"retry_after_seconds": wait})
    index = progress.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(plan["images"]) or pending.get("image_index") != index:
        raise asc_state_error("visual upload plan has invalid progress", code="MALFORMED_RESPONSE")
    client = context.get_asc_client()
    _upload_library(client, plan)
    image = plan["images"][index]
    if phase == "reserve_uncertain":
        if action == "attach_reservation":
            selected_id = _id(asset_id, "asset_id")
            attrs = _asset_details(client, plan, selected_id, image)
            if attrs.get("state") != "AWAITING_UPLOAD":
                raise asc_state_error("selected image is not an awaiting-upload reservation", code="BATCH_CONFLICT")
            progress["pending"] = {"phase": "reserved", "image_index": index, "asset_id": selected_id,
                                   "started_at_unix": int(time.time())}
        else:
            if asset_id is not None:
                raise validation_error("asset_id is only used for attach_reservation", field_name="asset_id")
            progress["pending"] = None
    else:
        if action != "retry" or asset_id is not None:
            raise validation_error("use retry without asset_id for a transfer or commit", field_name="action")
        selected_id = _id(pending.get("asset_id"), "asset_id")
        attrs = _asset_details(client, plan, selected_id, image)
        if attrs.get("state") != "AWAITING_UPLOAD":
            raise asc_state_error("Apple state changed; use the normal advance operation to reconcile it", code="BATCH_CONFLICT")
        progress["pending"] = {"phase": "reserved" if phase == "upload_uncertain" else "uploaded",
                               "image_index": index, "asset_id": selected_id, "started_at_unix": int(time.time())}
    progress.setdefault("events", []).append({"image_index": index, "operation": phase,
        "result": "retry_authorized_after_unknown_outcome" if action == "retry" else "reservation_attached_by_user",
        "previous_pending": pending})
    saved = _save_upload(store, plan_id, plan, progress)
    return {"plan_id": plan_id, "status": "recovery_recorded", "revision": saved["revision"], "progress": progress,
            "note": "This call made no Apple write. A previous request may still complete later; reservation identity is not proven by filename alone."}

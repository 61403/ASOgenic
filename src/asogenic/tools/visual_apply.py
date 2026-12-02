"""Guarded, one-step-at-a-time execution of saved screenshot placement batches."""
from __future__ import annotations

import copy
import time
from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error
from asogenic.tools import product_pages
from asogenic.tools.visual_batch import _build_visual_plan

_RECOVERY_WAIT_SECONDS = 120


def _load(store: Any, plan_id: str) -> dict[str, Any]:
    plan = store.load(plan_id)
    if not isinstance(plan, dict) or plan.get("kind") != "visual_batch_plan" or plan.get("schema_version") != 1:
        raise asc_state_error("visual batch plan not found or expired", code="NOT_FOUND")
    if not isinstance(plan.get("revision"), int) or isinstance(plan["revision"], bool) or plan["revision"] < 0:
        raise asc_state_error("visual batch plan has invalid progress", code="MALFORMED_RESPONSE")
    return plan


def _save(store: Any, plan_id: str, plan: dict[str, Any], progress: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(plan)
    updated["revision"] = plan["revision"] + 1
    updated["progress"] = progress
    if not store.compare_and_swap(plan_id, plan["revision"], updated):
        raise asc_state_error("visual batch changed concurrently; reload before continuing", code="BATCH_CONFLICT")
    return updated


def _fresh(plan: dict[str, Any]) -> dict[str, Any]:
    fresh = _build_visual_plan(app_id=plan["app_id"], platform=plan["platform"],
                               targets=[group["target"] for group in plan["groups"]])
    if any(fresh[key] != plan[key] for key in ("resolved_app_id", "version_id", "library_id")):
        raise asc_state_error("app, version, or asset library changed since the batch was prepared", code="BATCH_CONFLICT")
    if any(fresh["groups"][index]["limit"] != group["limit"] for index, group in enumerate(plan["groups"])):
        raise asc_state_error("Apple's group limit changed since the batch was prepared", code="BATCH_CONFLICT")
    return fresh


def _reconciled(pending: dict[str, Any], current: list[dict[str, str]]) -> bool:
    """Only accept the exact intended change; Apple may assign a new placement ID on create."""
    before = pending["before"]
    operation = pending["operation"]
    if operation == "create":
        old_ids = {row["placement_id"] for row in before}
        old_rows = [row for row in current if row["placement_id"] in old_ids]
        new_rows = [row for row in current if row["placement_id"] not in old_ids]
        return (old_rows == before and len(new_rows) == 1 and new_rows[0]["placement_type"] == "APP_SCREENSHOT"
                and new_rows[0]["asset_kind"] == "image" and new_rows[0]["asset_id"] == pending["asset_id"])
    if operation == "delete":
        return current == [row for row in before if row["placement_id"] != pending["placement_id"]]
    if operation == "order":
        by_id = {row["placement_id"]: row for row in before}
        return current == [by_id[identifier] for identifier in pending["placement_ids"]]
    raise asc_state_error("visual batch has an unknown pending action", code="MALFORMED_RESPONSE")


def _action(group: dict[str, Any], current: list[dict[str, str]]) -> dict[str, Any] | None:
    desired = group["target"]["asset_ids"]
    screenshots = [row for row in current if row["placement_type"] == "APP_SCREENSHOT"]
    by_asset = {row["asset_id"]: row["placement_id"] for row in screenshots}
    missing = [asset for asset in desired if asset not in by_asset]
    extras = [row for row in screenshots if row["asset_id"] not in desired]
    if missing and len(screenshots) < group["limit"]:
        return {"operation": "create", "asset_id": missing[0], "before": current}
    if extras:
        return {"operation": "delete", "placement_id": extras[0]["placement_id"], "before": current}
    if missing:
        raise asc_state_error("no room to add desired screenshots", code="BATCH_CONFLICT")
    desired_ids = [by_asset[asset] for asset in desired]
    ordered_screenshots = iter(desired_ids)
    ordered = [next(ordered_screenshots) if row["placement_type"] == "APP_SCREENSHOT" else row["placement_id"] for row in current]
    if ordered != [row["placement_id"] for row in current]:
        return {"operation": "order", "placement_ids": ordered, "before": current}
    return None


def advance_visual_batch(*, plan_id: str, confirm: bool) -> dict[str, Any]:
    """Advance at most one Apple mutation; re-read and reconcile instead of blind retry."""
    if not confirm:
        raise validation_error("explicit confirmation is required to apply a visual batch", field_name="confirm")
    store = context.get_snapshot_store()
    plan = _load(store, plan_id)
    fresh = _fresh(plan)
    progress = copy.deepcopy(plan.get("progress"))
    if progress is None:
        progress = {"group_index": 0, "expected": [group["before"] for group in plan["groups"]],
                    "pending": None, "events": [], "complete": False}
    if progress.get("complete"):
        if any(group["before"] != progress["expected"][position] for position, group in enumerate(fresh["groups"])):
            raise asc_state_error("a completed group changed after the batch finished", code="BATCH_CONFLICT")
        return {"plan_id": plan_id, "status": "complete", "progress": progress}
    index = progress["group_index"]
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(plan["groups"]):
        raise asc_state_error("visual batch has invalid progress", code="MALFORMED_RESPONSE")
    current = fresh["groups"][index]["before"]
    pending = progress.get("pending")
    if pending is not None:
        if _reconciled(pending, current):
            progress["expected"][index] = current
            progress["events"].append({"group_index": index, "operation": pending["operation"], "result": "verified"})
            progress["pending"] = None
            updated = _save(store, plan_id, plan, progress)
            return {"plan_id": plan_id, "status": "advanced", "revision": updated["revision"], "progress": progress}
        if current != pending["before"]:
            raise asc_state_error("Apple placements differ from both the prior state and the pending action", code="BATCH_CONFLICT")
        return {"plan_id": plan_id, "status": "pending_unverified", "progress": progress,
                "note": "The previous request's outcome is not visible. Do not retry the mutation until it is reconciled."}
    if current != progress["expected"][index]:
        raise asc_state_error("Apple placements changed since the last confirmed batch step", code="BATCH_CONFLICT")
    action = _action(plan["groups"][index], current)
    if action is None:
        progress["group_index"] += 1
        if progress["group_index"] == len(plan["groups"]):
            for position, group in enumerate(fresh["groups"]):
                if group["before"] != progress["expected"][position]:
                    raise asc_state_error("a completed group changed before final verification", code="BATCH_CONFLICT")
            progress["complete"] = True
        updated = _save(store, plan_id, plan, progress)
        return {"plan_id": plan_id, "status": "complete" if progress["complete"] else "advanced",
                "revision": updated["revision"], "progress": progress}
    action["started_at_unix"] = int(time.time())
    progress["pending"] = action
    claimed = _save(store, plan_id, plan, progress)
    target = plan["groups"][index]["target"]
    try:
        if _fresh(plan)["groups"][index]["before"] != action["before"]:
            raise asc_state_error("Apple placements changed immediately before the batch write", code="BATCH_CONFLICT")
    except Exception:
        # No Apple mutation has been attempted; clear the claim without losing its audit trail.
        progress["pending"] = None
        progress["events"].append({"group_index": index, "operation": action["operation"], "result": "cancelled_before_write"})
        _save(store, plan_id, claimed, progress)
        raise
    latest = _load(store, plan_id)
    if latest["revision"] != claimed["revision"] or (latest.get("progress") or {}).get("pending") != action:
        return {"plan_id": plan_id, "status": "superseded", "note": "The pending action changed before the Apple request was sent."}
    try:
        if action["operation"] == "create":
            product_pages.create_placement(asset_id=action["asset_id"], asset_kind="image", placement_type="APP_SCREENSHOT",
                placement_group=target["placement_group"], localization_id=target["localization_id"],
                localization_type=target["localization_type"])
        elif action["operation"] == "delete":
            product_pages.delete_placement(placement_id=action["placement_id"])
        else:
            product_pages.reorder_placements(localization_id=target["localization_id"], placement_group=target["placement_group"],
                placement_ids=action["placement_ids"], localization_type=target["localization_type"])
    except Exception:  # noqa: BLE001 - the request outcome can be unknown even on a transport failure
        return {"plan_id": plan_id, "status": "pending_unverified", "revision": claimed["revision"],
                "progress": progress, "note": "Apple request failed or its outcome is unknown; reconcile before retrying."}
    try:
        after = _fresh(plan)["groups"][index]["before"]
    except Exception:  # noqa: BLE001 - preserve the durable pending state if read-back fails
        return {"plan_id": plan_id, "status": "pending_unverified", "revision": claimed["revision"],
                "progress": progress, "note": "Apple accepted the request but independent read-back was unavailable."}
    if not _reconciled(action, after):
        return {"plan_id": plan_id, "status": "pending_unverified", "revision": claimed["revision"],
                "progress": progress, "note": "Apple's expected result is not yet visible; check again before retrying."}
    progress["expected"][index] = after
    progress["events"].append({"group_index": index, "operation": action["operation"], "result": "verified"})
    progress["pending"] = None
    updated = _save(store, plan_id, claimed, progress)
    return {"plan_id": plan_id, "status": "advanced", "revision": updated["revision"], "progress": progress}


def resolve_visual_batch_pending(*, plan_id: str, confirm: bool, acknowledge_late_write: bool) -> dict[str, Any]:
    """Reconcile a visible action or explicitly release an unresolved one for a later retry."""
    if not confirm:
        raise validation_error("explicit confirmation is required to resolve a pending action", field_name="confirm")
    store = context.get_snapshot_store()
    plan = _load(store, plan_id)
    progress = copy.deepcopy(plan.get("progress"))
    if not isinstance(progress, dict) or not isinstance(progress.get("pending"), dict):
        raise asc_state_error("visual batch has no pending action", code="NOT_FOUND")
    index = progress.get("group_index")
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(plan["groups"]):
        raise asc_state_error("visual batch has invalid progress", code="MALFORMED_RESPONSE")
    pending = progress["pending"]
    current = _fresh(plan)["groups"][index]["before"]
    if _reconciled(pending, current):
        progress["expected"][index] = current
        progress["events"].append({"group_index": index, "operation": pending["operation"], "result": "verified"})
        result = "verified"
    else:
        if current != pending["before"]:
            raise asc_state_error("Apple placements differ from both the prior state and the pending action", code="BATCH_CONFLICT")
        started = pending.get("started_at_unix")
        if not isinstance(started, int) or isinstance(started, bool):
            raise asc_state_error("pending action has no reliable start time; inspect Apple and prepare a new plan", code="BATCH_PENDING_UNVERIFIED")
        wait = _RECOVERY_WAIT_SECONDS - (int(time.time()) - started)
        if wait > 0:
            raise asc_state_error("pending request may still be in flight; wait before considering a retry",
                                  code="BATCH_PENDING_RECENT", detail={"retry_after_seconds": wait})
        if not acknowledge_late_write:
            raise validation_error("acknowledge that Apple may still apply the earlier request after a retry",
                                   field_name="acknowledge_late_write")
        progress["events"].append({"group_index": index, "operation": pending["operation"],
                                   "result": "retry_authorized_after_unknown_outcome", "pending_action": pending})
        result = "retry_authorized"
    progress["pending"] = None
    updated = _save(store, plan_id, plan, progress)
    return {"plan_id": plan_id, "status": result, "revision": updated["revision"], "progress": progress,
            "note": "No Apple mutation was sent by this call. A previous request may still complete later."}

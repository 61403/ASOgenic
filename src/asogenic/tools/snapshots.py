"""Capture and manage explicitly confirmed metadata baselines."""
from __future__ import annotations

from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error
from asogenic.session import session_key as make_session_key
from asogenic.tools.publish import _ALL_CONTENT_ATTRS

_CLEAR_FIELDS = {
    "subtitle": ("appInfoLocalizations", "subtitle"),
    "privacy_policy_url": ("appInfoLocalizations", "privacyPolicyUrl"),
    "promotional_text": ("appStoreVersionLocalizations", "promotionalText"),
    "marketing_url": ("appStoreVersionLocalizations", "marketingUrl"),
}


def capture_metadata_snapshot(
    *, session_key: str, app_id: str, platform: str, locale_ids: list[str], fields: list[str],
    confirm: bool, retention_days: int = 90,
) -> dict[str, Any]:
    """Capture approved targets and a fresh Apple baseline without performing an Apple write."""
    if not confirm:
        raise validation_error("explicit confirmation is required to save a snapshot", field_name="confirm")
    if not 1 <= retention_days <= 365:
        raise validation_error("retention_days must be between 1 and 365", field_name="retention_days")
    if not fields or len(fields) != len(set(fields)) or set(fields) - set(_ALL_CONTENT_ATTRS):
        raise validation_error("fields must be a non-empty list of unique supported field names", field_name="fields")
    if not locale_ids or len(locale_ids) != len(set(locale_ids)):
        raise validation_error("locale_ids must be non-empty and unique", field_name="locale_ids")
    session = context.SESSION_STORE.get(session_key)
    if session is None:
        raise asc_state_error("session not found", code="NOT_FOUND")
    for locale in locale_ids:
        record = session.get(locale)
        if record is None or not record.is_approved:
            raise validation_error(f"locale '{locale}' has no approved record", field_name="locale_ids")
        if record.approved_fields is not None and not set(fields) <= set(record.approved_fields):
            raise validation_error(f"fields exceed the approved patch for '{locale}'", field_name="fields")
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if session_key != make_session_key(bundle_id=app_id, platform=platform, version_id=resolved.version_id):
        raise validation_error("session does not match the resolved app, platform and version", field_name="session_key")
    actual = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    localizations: dict[str, Any] = {}
    for locale in locale_ids:
        record = session.get(locale)
        assert record is not None
        source = actual.get(locale)
        content = source.to_metadata() if source is not None else None
        localizations[locale] = {
            "app_info_localization_id": source.app_info_localization_id if source else None,
            "version_localization_id": source.version_localization_id if source else None,
            "before": {field: getattr(content, field) if content is not None else None for field in fields},
            "proposed": {field: getattr(record.generated_content, field) for field in fields},
        }
    data = {"kind": "metadata_baseline", "schema_version": 1, "app_id": app_id, "platform": platform,
            "app_info_id": resolved.app_info_id, "version_id": resolved.version_id, "fields": fields,
            "localizations": localizations}
    snapshot_id = context.get_snapshot_store().create(data, retention_days=retention_days)
    return {"snapshot_id": snapshot_id, "snapshot": data,
            "note": "Baseline only: no Apple write or outcome is recorded. Recheck Apple state immediately before writing."}


def get_metadata_snapshot(*, snapshot_id: str) -> dict[str, Any]:
    data = context.get_snapshot_store().load(snapshot_id)
    if data is None:
        raise asc_state_error("snapshot not found or expired", code="NOT_FOUND")
    return {"snapshot_id": snapshot_id, "snapshot": data}


def list_metadata_snapshots() -> dict[str, Any]:
    return {"snapshots": context.get_snapshot_store().list()}


def delete_metadata_snapshot(*, snapshot_id: str, confirm: bool) -> dict[str, Any]:
    if not confirm:
        raise validation_error("explicit confirmation is required to delete a snapshot", field_name="confirm")
    return {"deleted": context.get_snapshot_store().delete(snapshot_id)}


def purge_expired_metadata_snapshots() -> dict[str, Any]:
    return {"deleted": context.get_snapshot_store().purge_expired()}


def publish_metadata_snapshot(*, snapshot_id: str, session_key: str, confirm: bool, retention_days: int = 90) -> dict[str, Any]:
    """Publish an unchanged approved plan after comparing its saved baseline to Apple."""
    if not confirm:
        raise validation_error("explicit confirmation is required to publish", field_name="confirm")
    if not 1 <= retention_days <= 365:
        raise validation_error("retention_days must be between 1 and 365", field_name="retention_days")
    store = context.get_snapshot_store()
    baseline = store.load(snapshot_id)
    if baseline is None or baseline.get("kind") != "metadata_baseline" or baseline.get("schema_version") != 1:
        raise asc_state_error("baseline snapshot not found or expired", code="NOT_FOUND")
    session = context.SESSION_STORE.get(session_key)
    if session is None:
        raise asc_state_error("session not found", code="NOT_FOUND")
    app_id, platform = baseline["app_id"], baseline["platform"]
    fields, locales = baseline["fields"], baseline["localizations"]
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if (session_key != make_session_key(bundle_id=app_id, platform=platform, version_id=resolved.version_id)
            or resolved.version_id != baseline["version_id"] or resolved.app_info_id != baseline["app_info_id"]):
        raise validation_error("snapshot does not match the current app and version", field_name="snapshot_id")
    actual = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    conflicts = []
    for locale, captured in locales.items():
        record = session.get(locale)
        if record is None or not record.is_approved or (
            record.approved_fields is not None and not set(fields) <= set(record.approved_fields)
        ):
            conflicts.append({"locale": locale, "field": None, "reason": "approval changed"})
            continue
        current = actual.get(locale)
        content = current.to_metadata() if current is not None else None
        if (record.app_info_localization_id != captured["app_info_localization_id"] or
                record.version_localization_id != captured["version_localization_id"] or
                (current.app_info_localization_id if current else None) != captured["app_info_localization_id"] or
                (current.version_localization_id if current else None) != captured["version_localization_id"]):
            conflicts.append({"locale": locale, "field": None, "reason": "localization IDs changed"})
        for field in fields:
            if getattr(record.generated_content, field) != captured["proposed"][field]:
                conflicts.append({"locale": locale, "field": field, "reason": "approved value changed"})
            value = getattr(content, field) if content is not None else None
            if value != captured["before"][field]:
                conflicts.append({"locale": locale, "field": field, "reason": "Apple baseline changed"})
    if conflicts:
        return {"snapshot_id": snapshot_id, "published": False, "conflicts": conflicts}
    # Persist a pending record before any Apple mutation, so an interrupted process leaves
    # an auditable indication that the outcome must be checked manually.
    pending_id = store.create({"kind": "metadata_publish_pending", "baseline_id": snapshot_id,
                               "baseline": baseline}, retention_days=retention_days)
    from asogenic.tools.publish import publish

    try:
        all_results: list[dict[str, Any]] = []
        for locale, captured in locales.items():
            # A batch can take time. Re-read each locale immediately before its own write;
            # Apple still offers no atomic compare-and-swap between this read and the PATCH.
            current_app = client.resolve_app(app_id, platform=platform)
            if current_app.app_info_id != baseline["app_info_id"] or current_app.version_id != baseline["version_id"]:
                all_results.extend({"locale": locale, "field": field, "result": "skipped",
                                    "error": "app or version changed"} for field in fields)
                continue
            current = client.fetch_all_localizations(current_app.app_info_id, current_app.version_id).get(locale)
            current_content = current.to_metadata() if current is not None else None
            staged = session.get(locale)
            if (staged is None or not staged.is_approved or
                    (staged.approved_fields is not None and not set(fields) <= set(staged.approved_fields)) or
                    staged.app_info_localization_id != captured["app_info_localization_id"] or
                    staged.version_localization_id != captured["version_localization_id"] or
                    (current.app_info_localization_id if current else None) != captured["app_info_localization_id"] or
                    (current.version_localization_id if current else None) != captured["version_localization_id"] or
                    any(getattr(staged.generated_content, field) != captured["proposed"][field] or
                        (getattr(current_content, field) if current_content is not None else None) != captured["before"][field]
                        for field in fields)):
                all_results.extend({"locale": locale, "field": field, "result": "skipped",
                                    "error": "approval or Apple baseline changed before write"} for field in fields)
                continue
            locale_outcome = publish(session_key=session_key, app_id=app_id, platform=platform,
                                     locale_ids=[locale], fields=fields)
            all_results.extend(locale_outcome["results"])
        outcome = {"results": all_results}
        after_locales = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
        after = {locale: {field: getattr(after_locales[locale].to_metadata(), field)
                          if locale in after_locales else None for field in fields} for locale in locales}
        receipt = {"kind": "metadata_publish_receipt", "schema_version": 1, "baseline_id": snapshot_id,
                   "pending_id": pending_id, "baseline": baseline, "outcome": outcome, "after": after}
        receipt_id = store.create(receipt, retention_days=retention_days)
    except Exception as exc:
        raise asc_state_error("Publish or verification did not complete; inspect Apple state and the pending record",
                              code="PUBLISH_OUTCOME_UNKNOWN", detail={"baseline_id": snapshot_id,
                                                                         "pending_id": pending_id}) from exc
    return {"snapshot_id": snapshot_id, "pending_id": pending_id, "receipt_id": receipt_id,
            "published": any(item.get("result") in {"posted", "patched"} for item in outcome["results"]),
            "outcome": outcome, "after": after,
            "note": "Writes are not transactional; inspect every result and read-back. Apple may change concurrently."}


def plan_metadata_rollback(*, receipt_id: str) -> dict[str, Any]:
    """Compare a verified publish receipt with current Apple state; do not write."""
    receipt = context.get_snapshot_store().load(receipt_id)
    if receipt is None or receipt.get("kind") != "metadata_publish_receipt" or receipt.get("schema_version") != 1:
        raise asc_state_error("publish receipt not found or expired", code="NOT_FOUND")
    baseline = receipt["baseline"]
    client = context.get_asc_client()
    resolved = client.resolve_app(baseline["app_id"], platform=baseline["platform"])
    if resolved.app_info_id != baseline["app_info_id"] or resolved.version_id != baseline["version_id"]:
        raise asc_state_error("app or version changed since publication", code="CONFLICT")
    actual = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    outcomes = {(r["locale"], r["field"]): r["result"] for r in receipt["outcome"]["results"]}
    entries = []
    for locale, captured in baseline["localizations"].items():
        current = actual.get(locale)
        content = current.to_metadata() if current is not None else None
        for field in baseline["fields"]:
            before = captured["before"][field]
            written = captured["proposed"][field]
            saved = receipt["after"][locale][field]
            current_value = getattr(content, field) if content is not None else None
            reason = None
            if outcomes.get((locale, field)) not in {"patched", "posted"}:
                reason = "field has no successful write result"
            elif saved != written:
                reason = "publish read-back did not match the approved value"
            elif current_value != saved:
                reason = "Apple value changed since publish read-back"
            elif current is None or (field in {"name", "subtitle", "privacy_policy_url"} and
                                     current.app_info_localization_id is None) or (
                    field not in {"name", "subtitle", "privacy_policy_url"} and
                    current.version_localization_id is None):
                reason = "current localization is missing"
            elif field in {"name", "subtitle", "privacy_policy_url"} and (
                    current.app_info_localization_id != captured["app_info_localization_id"]):
                reason = "app info localization identity changed"
            elif field not in {"name", "subtitle", "privacy_policy_url"} and (
                    current.version_localization_id != captured["version_localization_id"]):
                reason = "version localization identity changed"
            elif before is None or (before == "" and field not in _CLEAR_FIELDS):
                reason = "empty or missing prior value cannot be safely restored for this field"
            elif field in {"description", "keywords", "whats_new", "support_url", "marketing_url"} and not resolved.is_editable:
                reason = "version not editable"
            entries.append({"locale": locale, "field": field, "current": current_value, "restore": before,
                            "action": "clear" if before == "" and field in _CLEAR_FIELDS else "restore",
                            "result": "blocked" if reason else "ready", "reason": reason})
    return {"receipt_id": receipt_id, "results": entries,
            "note": "Preview only; recheck immediately before rollback. Apple does not provide an atomic compare-and-swap."}


def rollback_metadata_snapshot(
    *, receipt_id: str, selections: dict[str, list[str]], confirm: bool, retention_days: int = 90
) -> dict[str, Any]:
    """Restore specifically selected eligible fields, persisting an audit receipt."""
    if not confirm:
        raise validation_error("explicit confirmation is required to roll back", field_name="confirm")
    if not 1 <= retention_days <= 365:
        raise validation_error("retention_days must be between 1 and 365", field_name="retention_days")
    if not selections or any(not fields or len(fields) != len(set(fields)) for fields in selections.values()):
        raise validation_error("select unique fields for at least one locale", field_name="selections")
    store = context.get_snapshot_store()
    receipt = store.load(receipt_id)
    if receipt is None or receipt.get("kind") != "metadata_publish_receipt":
        raise asc_state_error("publish receipt not found or expired", code="NOT_FOUND")
    baseline = receipt["baseline"]
    for locale, fields in selections.items():
        if locale not in baseline["localizations"] or set(fields) - set(baseline["fields"]):
            raise validation_error("selection contains fields outside the receipt", field_name="selections")
    plan = plan_metadata_rollback(receipt_id=receipt_id)
    indexed = {(r["locale"], r["field"]): r for r in plan["results"]}
    blocked = [indexed[(locale, field)] for locale, fields in selections.items() for field in fields
               if indexed[(locale, field)]["result"] != "ready"]
    if blocked:
        return {"receipt_id": receipt_id, "rolled_back": False, "conflicts": blocked}
    pending_id = store.create({"kind": "metadata_rollback_pending", "receipt_id": receipt_id,
                               "selections": selections, "baseline": baseline}, retention_days=retention_days)
    from asogenic.models.metadata import (
        LocaleState,
        LocalizationRecord,
        MetadataLocalization,
        PublishScope,
    )
    from asogenic.tools.publish import _publish_one_locale, _safe_error_message

    client = context.get_asc_client()
    results: list[dict[str, Any]] = []
    try:
        for locale, fields in selections.items():
            # Check again for each locale; no ASC compare-and-swap is available, so an edit
            # between this read and the write remains a race and is reported in the tool contract.
            current_plan = plan_metadata_rollback(receipt_id=receipt_id)
            entries = {(r["locale"], r["field"]): r for r in current_plan["results"]}
            blocked_now = [entries[(locale, field)] for field in fields
                           if entries[(locale, field)]["result"] != "ready"]
            if blocked_now:
                results.extend({"locale": locale, "field": field, "result": "skipped",
                                "error": entries[(locale, field)]["reason"] or
                                         "another selected field changed; locale rollback was skipped"}
                               for field in fields)
                continue
            resolved = client.resolve_app(baseline["app_id"], platform=baseline["platform"])
            if resolved.app_info_id != baseline["app_info_id"] or resolved.version_id != baseline["version_id"]:
                results.extend({"locale": locale, "field": field, "result": "skipped",
                                "error": "app or version changed"} for field in fields)
                continue
            current = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id).get(locale)
            if current is None:
                results.extend({"locale": locale, "field": field, "result": "skipped",
                                "error": "localization no longer exists"} for field in fields)
                continue
            current_values = current.to_metadata()
            eligible = []
            for field in fields:
                if getattr(current_values, field) != receipt["after"][locale][field]:
                    results.append({"locale": locale, "field": field, "result": "skipped",
                                    "error": "Apple value changed since publish read-back"})
                elif ((field in {"name", "subtitle", "privacy_policy_url"} and
                       current.app_info_localization_id != baseline["localizations"][locale]["app_info_localization_id"]) or
                      (field not in {"name", "subtitle", "privacy_policy_url"} and
                       current.version_localization_id != baseline["localizations"][locale]["version_localization_id"])):
                    results.append({"locale": locale, "field": field, "result": "skipped",
                                    "error": "localization identity changed"})
                elif field in {"description", "keywords", "whats_new", "support_url", "marketing_url"} and not resolved.is_editable:
                    results.append({"locale": locale, "field": field, "result": "skipped",
                                    "error": "version not editable"})
                elif (field in {"name", "subtitle", "privacy_policy_url"} and
                      current.app_info_localization_id is None) or (
                        field not in {"name", "subtitle", "privacy_policy_url"} and
                        current.version_localization_id is None):
                    results.append({"locale": locale, "field": field, "result": "skipped",
                                    "error": "current localization is missing"})
                else:
                    eligible.append(field)
            if not eligible:
                continue
            clear_fields = [field for field in eligible if baseline["localizations"][locale]["before"][field] == ""]
            restore_fields = [field for field in eligible if field not in clear_fields]
            restored = MetadataLocalization(**{field: baseline["localizations"][locale]["before"][field]
                                               for field in restore_fields})
            record = LocalizationRecord(id=locale, display_name=locale, existing_content=current.to_metadata(),
                                        app_info_localization_id=current.app_info_localization_id,
                                        version_localization_id=current.version_localization_id,
                                        generated_content=restored, state=LocaleState.APPROVED)
            key = make_session_key(bundle_id=baseline["app_id"], platform=baseline["platform"],
                                   version_id=resolved.version_id)
            session = context.SESSION_STORE.get(key)
            if session is not None:
                session.clear_published(locale)
                cached = session.get(locale)
                if cached is not None:
                    cached.is_approved = False
                context.SESSION_STORE.flush(key)
            if restore_fields:
                results.extend(_publish_one_locale(client, resolved, record, scope=PublishScope.ALL, fields=set(restore_fields)))
            for field in clear_fields:
                resource, attribute = _CLEAR_FIELDS[field]
                resource_id = (current.app_info_localization_id if resource == "appInfoLocalizations"
                               else current.version_localization_id)
                if resource_id is None:
                    results.append({"locale": locale, "field": field, "result": "skipped", "action": "clear",
                                    "error": "localization no longer exists"})
                    continue
                try:
                    client.update_resource(resource, resource_id, attributes={attribute: None})
                    results.append({"locale": locale, "field": field, "result": "patched", "action": "clear"})
                except Exception as exc:  # noqa: BLE001 - isolate and safely report per-field Apple errors
                    results.append({"locale": locale, "field": field, "result": "failed", "action": "clear",
                                    "error": _safe_error_message(exc)})
        resolved = client.resolve_app(baseline["app_id"], platform=baseline["platform"])
        after_locales = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
        after = {locale: {field: getattr(after_locales[locale].to_metadata(), field)
                          if locale in after_locales else None for field in fields}
                 for locale, fields in selections.items()}
        audit_id = store.create({"kind": "metadata_rollback_receipt", "receipt_id": receipt_id,
                                 "pending_id": pending_id, "selections": selections, "outcome": results,
                                 "after": after}, retention_days=retention_days)
    except Exception as exc:
        raise asc_state_error("Rollback or verification did not complete; inspect Apple state and the pending record",
                              code="ROLLBACK_OUTCOME_UNKNOWN", detail={"receipt_id": receipt_id,
                                                                          "pending_id": pending_id}) from exc
    return {"receipt_id": receipt_id, "pending_id": pending_id, "audit_id": audit_id, "outcome": results,
            "after": after, "note": "Rollback is not transactional; inspect every field and read-back."}

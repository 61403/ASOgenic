"""Phase 3 tools: validate, diff, approve, publish. Source: docs/interfaces/mcp-tools.md
#Review & validation / #Publish, docs/use-cases/05-publish.md.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any

from asogenic import context
from asogenic.errors import ASOgenicError, asc_state_error, validation_error
from asogenic.logging_config import get_logger
from asogenic.models.metadata import (
    FIELD_LIMITS,
    TRANSLATABLE,
    LocaleState,
    MetadataField,
    MetadataLocalization,
    PublishScope,
    measured_length,
)
from asogenic.session import matches_resolved_session

logger = get_logger(__name__)


def _safe_error_message(exc: Exception) -> str:
    """Never surface a raw exception's text to the MCP caller — an ASOgenicError already carries a
    clean, typed message (str(exc) is "[category:code] message"); anything else (httpx transport
    errors, etc.) might embed request/response internals, so log the full detail server-side and
    return a generic summary instead."""
    if isinstance(exc, ASOgenicError):
        return str(exc)
    logger.warning("unexpected error during ASC write", exc_info=exc)
    return "unexpected error contacting App Store Connect (see server logs)"

_DUPLICATE_LOCALE_CODE = "ENTITY_ERROR.ATTRIBUTE.INVALID.DUPLICATE"


def _is_duplicate_locale_error(exc: Exception) -> bool:
    """True when ASC rejected a create because a localization for this locale already exists —
    confirmed live: a create that times out client-side (or is retried after an ambiguous batch
    failure) can still land on ASC's side, so the next create attempt for the same locale gets
    this exact code back. Recoverable by looking up the real id and switching to update."""
    return isinstance(exc, ASOgenicError) and exc.code == _DUPLICATE_LOCALE_CODE


_FIELD_ATTR = {
    MetadataField.NAME: "name",
    MetadataField.SUBTITLE: "subtitle",
    MetadataField.DESCRIPTION: "description",
    MetadataField.KEYWORDS: "keywords",
    MetadataField.PROMOTIONAL_TEXT: "promotional_text",
    MetadataField.WHATS_NEW: "whats_new",
}


def _record_from_dict(data: dict[str, Any]) -> MetadataLocalization:
    return MetadataLocalization(**{k: v for k, v in data.items() if k in _FIELD_ATTR.values() or k in _ALL_CONTENT_ATTRS})


_ALL_CONTENT_ATTRS = sorted(set(_FIELD_ATTR.values()) | {"marketing_url", "support_url", "privacy_policy_url", "privacy_choices_url", "privacy_policy_text"})


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _content_hash(content: MetadataLocalization, *, scope: PublishScope, fields: set[str] | None = None) -> str:
    """Idempotency key for one locale's publish: identical field content plus scope must
    reproduce the same hash, so a retried asogenic_publish call for content already fully written
    can be recognized as a no-op instead of double-submitting to ASC."""
    payload = {attr: getattr(content, attr) for attr in _ALL_CONTENT_ATTRS}
    payload["__scope__"] = scope.value
    if fields is not None:
        payload = {attr: getattr(content, attr) for attr in sorted(fields)}
        payload["__fields__"] = sorted(fields)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_record(*, record: dict[str, Any]) -> dict[str, Any]:
    """{fields_over_limit: [{field, limit, measured}]}"""
    localization = _record_from_dict(record)
    over_limit = []
    for field in TRANSLATABLE:
        attr = _FIELD_ATTR[field]
        value = getattr(localization, attr)
        measured = measured_length(field, value)
        limit = FIELD_LIMITS[field].limit
        if measured > limit:
            over_limit.append({"field": field.value, "limit": limit, "measured": measured})
    return {"fields_over_limit": over_limit}


def diff_locale(*, generated: dict[str, Any], existing: dict[str, Any] | None) -> dict[str, Any]:
    """Field-by-field {before, after} for every field that differs."""
    generated_loc = _record_from_dict(generated)
    existing_loc = _record_from_dict(existing) if existing else MetadataLocalization()

    all_attrs = set(_FIELD_ATTR.values()) | {"marketing_url", "support_url", "privacy_policy_url", "privacy_choices_url", "privacy_policy_text"}
    diff: dict[str, dict[str, str]] = {}
    for attr in all_attrs:
        before = getattr(existing_loc, attr)
        after = getattr(generated_loc, attr)
        if before != after:
            diff[attr] = {"before": before, "after": after}
    return diff


def approve_locale(*, session_key: str, locale_id: str, content: dict[str, Any] | None = None, patch: dict[str, str] | None = None) -> dict[str, Any]:
    """`content`, if given, replaces the record's generated_content before approving — this is how
    the client (which holds the AI-generated/edited text; the server never does) hands its final
    per-locale content back before the approval gate. Per docs/use-cases/04-review-and-validation.md
    the gate requires no field over its limit and a non-empty name."""
    session = context.SESSION_STORE.get(session_key)
    if session is None:
        raise asc_state_error(f"no session '{session_key}'", code="NOT_FOUND")
    record = session.get(locale_id)
    if record is None:
        raise asc_state_error(
            f"no fetched/generated record for locale '{locale_id}' in session '{session_key}'",
            code="NOT_FOUND",
        )
    if content is not None and patch is not None:
        raise validation_error("content and patch cannot be combined", field_name="patch")
    candidate = record.generated_content
    if content is not None:
        candidate = _record_from_dict(content)
    if patch is not None:
        if not patch or set(patch) - set(_ALL_CONTENT_ATTRS) or any(not isinstance(v, str) or not v.strip() for v in patch.values()):
            raise validation_error("patch requires supported fields with non-empty string values", field_name="patch")
        candidate = replace(candidate, **patch)
    if not _has_text(candidate.name):
        raise asc_state_error(f"locale '{locale_id}' has an empty name — cannot approve", code="STATE_ERROR")
    over_limit = candidate.fields_over_limit
    if over_limit:
        raise asc_state_error(
            f"locale '{locale_id}' has fields over their limit: {', '.join(f.value for f in over_limit)}",
            code="STATE_ERROR",
        )
    record.generated_content = candidate
    if patch is not None:
        record.approved_fields = sorted(patch)
    elif content is not None:
        record.approved_fields = None
    session.approve(locale_id)
    context.SESSION_STORE.flush(session_key)
    return {"state": "approved"}


def _write_with_isolation(
    payload: dict[str, str], do_call: Any, *, atomic: bool = False
) -> tuple[list[str], dict[str, str]]:
    """Try writing every field in `payload` in one call; if that fails, retry field-by-field so
    one invalid field (e.g. `whats_new` on a version that's never shipped, which ASC rejects
    with STATE_ERROR right up until the first release exists) doesn't take every other,
    perfectly valid field in the same batch down with it — confirmed live: a batched PATCH
    with description/keywords/promotional_text/whats_new failed all four fields on a
    never-shipped app, even though only whats_new was actually invalid; dropping whats_new and
    resubmitting the other three succeeded. Returns (succeeded_attrs, {failed_attr: error})."""
    try:
        do_call(payload)
        return list(payload), {}
    except Exception as exc:  # noqa: BLE001 - report failed or unverified writes without exposing internals
        if atomic:
            return [], {attr: _safe_error_message(exc) for attr in payload}
        succeeded: list[str] = []
        failed: dict[str, str] = {}
        for attr, value in payload.items():
            try:
                do_call({attr: value})
                succeeded.append(attr)
            except Exception as inner_exc:  # noqa: BLE001 - reported per-field, not raised
                failed[attr] = _safe_error_message(inner_exc)
        if not succeeded and not failed:
            # payload was non-empty but the loop above didn't run (shouldn't happen) — surface
            # the original batch error rather than silently reporting nothing.
            failed = {attr: _safe_error_message(exc) for attr in payload}
        return succeeded, failed


def _publish_one_locale(
    client: Any, resolved: Any, record: Any, *, scope: PublishScope, fields: set[str] | None = None,
    atomic_fields: bool = False,
) -> list[dict[str, Any]]:
    """Publish one approved LocalizationRecord's non-empty, in-scope, in-limit fields.
    Returns per-field results; does not mutate record.state (the caller decides published vs
    approved based on whether every field was written)."""
    content = record.generated_content
    limited_fields = scope.limited_fields

    results: list[dict[str, Any]] = []
    if fields is not None:
        for attr in sorted(fields):
            if not _has_text(getattr(content, attr)):
                results.append({"locale": record.id, "field": attr, "result": "skipped",
                                "error": "empty values cannot be published"})
    else:
        attrs = (set(_ALL_CONTENT_ATTRS) if limited_fields is None else
                 {_FIELD_ATTR[field] for field in limited_fields} | {"privacy_policy_url", "privacy_choices_url", "privacy_policy_text", "support_url", "marketing_url"})
        for attr in sorted(attrs):
            value = getattr(content, attr)
            if value is not None and value != "" and not _has_text(value):
                results.append({"locale": record.id, "field": attr, "result": "skipped",
                                "error": "empty values cannot be published"})

    # App-level fields (appInfoLocalizations): name, subtitle, privacy URL — always publishable.
    app_level_attrs = {MetadataField.NAME: "name", MetadataField.SUBTITLE: "subtitle"}
    app_level_payload = {}
    for field, attr in app_level_attrs.items():
        if (fields is not None and attr not in fields) or (limited_fields is not None and field not in limited_fields):
            continue
        value = getattr(content, attr)
        if _has_text(value):
            app_level_payload[attr] = value
    # privacy_policy_url isn't a MetadataField (it's not AI-generated/translatable, and isn't
    # scope-limited), but it lives on the same appInfoLocalizations resource as name/subtitle —
    # this used to be read (fetch_source, diff_locale) but never actually written anywhere,
    # which left asogenic_get_release_readiness's own "privacy_policy_url is not set" blocker
    # permanently unfixable through any tool this server offers.
    for attr in ("privacy_policy_url", "privacy_choices_url", "privacy_policy_text"):
        if _has_text(getattr(content, attr)) and (fields is None or attr in fields):
            app_level_payload[attr] = getattr(content, attr)

    if app_level_payload:
        had_app_info_id = record.app_info_localization_id is not None
        recovered_app_info = {"used": False}

        def _write_app_level(payload: dict[str, str]) -> None:
            if record.app_info_localization_id:
                client.update_app_info_localization(record.app_info_localization_id, **payload)
                return
            try:
                new_id = client.create_app_info_localization(
                    app_info_id=resolved.app_info_id, locale=record.id, **payload
                )
                record.app_info_localization_id = new_id
            except ASOgenicError as exc:
                if not _is_duplicate_locale_error(exc):
                    raise
                existing = client.list_app_info_localizations(resolved.app_info_id).get(record.id)
                if existing is None or existing.app_info_localization_id is None:
                    raise
                record.app_info_localization_id = existing.app_info_localization_id
                recovered_app_info["used"] = True
                client.update_app_info_localization(record.app_info_localization_id, **payload)

        succeeded, failed = _write_with_isolation(app_level_payload, _write_app_level, atomic=atomic_fields)
        method = "patched" if had_app_info_id or recovered_app_info["used"] else "posted"
        for attr in succeeded:
            results.append({"locale": record.id, "field": attr, "result": method})
        for attr, error in failed.items():
            results.append({"locale": record.id, "field": attr, "result": "failed", "error": error})

    # Version-level fields (appStoreVersionLocalizations) require an editable version except
    # promotional_text, which Apple allows changing independently. support_url and marketing_url
    # aren't MetadataFields (not AI-generated/translatable,
    # like privacy_policy_url) but live on this same resource — confirmed live against a real
    # submission attempt that support_url specifically was readable but never actually written
    # by this function, the same bug class privacy_policy_url had on appInfoLocalizations.
    version_required = {MetadataField.DESCRIPTION: "description", MetadataField.KEYWORDS: "keywords", MetadataField.WHATS_NEW: "whats_new"}
    promo_field = {MetadataField.PROMOTIONAL_TEXT: "promotional_text"}

    version_payload = {}
    for field, attr in {**version_required, **promo_field}.items():
        if (fields is not None and attr not in fields) or (limited_fields is not None and field not in limited_fields):
            continue
        value = getattr(content, attr)
        if not _has_text(value):
            continue
        if field in version_required and not resolved.is_editable:
            results.append({"locale": record.id, "field": attr, "result": "skipped", "error": "version not editable"})
            continue
        if field in promo_field and resolved.version_id is None:
            results.append({"locale": record.id, "field": attr, "result": "skipped", "error": "no version exists"})
            continue
        version_payload[attr] = value
    for attr in ("support_url", "marketing_url"):
        if fields is not None and attr not in fields:
            continue
        value = getattr(content, attr)
        if not _has_text(value):
            continue
        if resolved.version_id is None:
            results.append({"locale": record.id, "field": attr, "result": "skipped", "error": "no version exists"})
            continue
        if not resolved.is_editable:
            results.append({"locale": record.id, "field": attr, "result": "skipped", "error": "version not editable"})
            continue
        version_payload[attr] = value

    if version_payload:
        if resolved.version_id is None:
            for attr in version_payload:
                results.append({"locale": record.id, "field": attr, "result": "skipped", "error": "no version exists"})
        else:
            had_version_loc_id = record.version_localization_id is not None
            recovered_version = {"used": False}

            def _write_version_level(payload: dict[str, str]) -> None:
                if record.version_localization_id:
                    client.update_app_store_version_localization(record.version_localization_id, **payload)
                    return
                try:
                    new_id = client.create_app_store_version_localization(
                        version_id=resolved.version_id, locale=record.id, **payload
                    )
                    record.version_localization_id = new_id
                except ASOgenicError as exc:
                    if not _is_duplicate_locale_error(exc):
                        raise
                    existing = client.list_app_store_version_localizations(resolved.version_id).get(record.id)
                    if existing is None or existing.version_localization_id is None:
                        raise
                    record.version_localization_id = existing.version_localization_id
                    recovered_version["used"] = True
                    client.update_app_store_version_localization(record.version_localization_id, **payload)

            succeeded, failed = _write_with_isolation(version_payload, _write_version_level, atomic=atomic_fields)
            method = "patched" if had_version_loc_id or recovered_version["used"] else "posted"
            for attr in succeeded:
                results.append({"locale": record.id, "field": attr, "result": method})
            for attr, error in failed.items():
                results.append({"locale": record.id, "field": attr, "result": "failed", "error": error})

    return results


def publish(*, session_key: str, app_id: str, platform: str, locale_ids: list[str], scope: str = "all", fields: list[str] | None = None,
            _expected_before: dict[str, dict[str, Any]] | None = None,
            _preflight_only: bool = False, _atomic_fields: bool = False) -> dict[str, Any]:
    """POST/PATCH approved, non-empty, in-scope, in-limit fields for each named locale.
    Per docs/use-cases/05-publish.md: over-limit records are excluded before the request; a
    record is 'published' only once every non-empty field was actually written."""
    if scope in _ALL_CONTENT_ATTRS and fields is None:
        fields, scope = [scope], "all"
    try:
        publish_scope = PublishScope(scope)
    except ValueError as exc:
        valid = ", ".join(s.value for s in PublishScope)
        raise validation_error(
            f"unknown publish scope '{scope}' (expected one of: {valid}; use fields with scope all for individual fields)", field_name="scope"
        ) from exc
    selected_fields = None
    if fields is not None:
        if scope != "all":
            raise validation_error("fields cannot be combined with a non-default scope", field_name="fields")
        if not fields or len(fields) != len(set(fields)) or set(fields) - set(_ALL_CONTENT_ATTRS):
            raise validation_error("fields must be a non-empty list of unique supported field names", field_name="fields")
        selected_fields = set(fields)
    session = context.SESSION_STORE.get(session_key)
    if session is None:
        raise asc_state_error(f"no session '{session_key}'", code="NOT_FOUND")

    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if not matches_resolved_session(session_key, requested_id=app_id, resolved=resolved, platform=platform):
        raise validation_error("session does not match the resolved app, platform and version; use the session key for the current resolved version", field_name="session_key")

    # Check the effective full localization against fresh Apple data before the first write.
    # Publishing a narrow patch must preserve omitted values, but it must not quietly leave a
    # populated localization with required submission fields missing.
    candidates = []
    for locale_id in locale_ids:
        record = session.get(locale_id)
        if record is None or not record.is_approved:
            continue
        if record.approved_fields is not None and (
            selected_fields is None or not selected_fields <= set(record.approved_fields)
        ):
            continue
        over_limit = record.generated_content.fields_over_limit
        in_scope = over_limit if publish_scope.limited_fields is None else over_limit & publish_scope.limited_fields
        if selected_fields is not None:
            in_scope = {field for field in in_scope if _FIELD_ATTR[field] in selected_fields}
        if not in_scope:
            candidates.append(record)
    if candidates:
        actual = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
        blockers = []
        required = {"name", "description", "keywords", "support_url", "privacy_policy_url"}
        for record in candidates:
            apple = actual.get(record.id)
            before = apple.to_metadata() if apple is not None else MetadataLocalization()
            for attr, expected in (_expected_before or {}).get(record.id, {}).items():
                observed = getattr(before, attr) if apple is not None else None
                if observed != expected:
                    blockers.append({"locale": record.id, "field": attr, "result": "blocked",
                                     "before": observed, "proposed": getattr(record.generated_content, attr),
                                     "error": "Apple baseline changed before write"})
            for attr in sorted(required):
                proposed = getattr(record.generated_content, attr)
                field = next((key for key, value in _FIELD_ATTR.items() if value == attr), None)
                selected = (selected_fields is None or attr in selected_fields) and (
                    field is None or publish_scope.limited_fields is None or field in publish_scope.limited_fields
                )
                if attr in {"description", "keywords", "support_url"} and not resolved.is_editable:
                    selected = False
                after = proposed if selected and _has_text(proposed) else getattr(before, attr)
                if not _has_text(after):
                    blockers.append({"locale": record.id, "field": attr, "result": "blocked",
                                     "before": getattr(before, attr), "proposed": proposed,
                                     "error": "required localized field would be empty"})
        if blockers:
            return {"results": blockers, "published": False,
                    "note": "Preflight failed; no localizations were written. Apple data may change after this check."}

    if _preflight_only:
        return {"preflight_passed": True, "published": False, "results": []}

    all_results: list[dict[str, Any]] = []
    pending_verification: dict[str, tuple[Any, str, list[dict[str, Any]]]] = {}
    for locale_id in locale_ids:
        record = session.get(locale_id)
        if record is None:
            all_results.append({"locale": locale_id, "field": None, "result": "skipped", "error": "not found in session"})
            continue
        if not record.is_approved:
            all_results.append({"locale": locale_id, "field": None, "result": "skipped", "error": "not approved"})
            continue

        if record.approved_fields is not None and (
            selected_fields is None or not selected_fields <= set(record.approved_fields)
        ):
            all_results.append({"locale": locale_id, "field": None, "result": "skipped",
                                "error": "publish fields exceed the approved patch"})
            continue

        over_limit = record.generated_content.fields_over_limit
        in_scope_over_limit = over_limit if publish_scope.limited_fields is None else over_limit & publish_scope.limited_fields
        if selected_fields is not None:
            in_scope_over_limit = {f for f in in_scope_over_limit if _FIELD_ATTR[f] in selected_fields}
        if in_scope_over_limit:
            all_results.append(
                {
                    "locale": locale_id, "field": None, "result": "skipped",
                    "error": f"over limit: {', '.join(f.value for f in in_scope_over_limit)}",
                }
            )
            continue

        content_hash = _content_hash(record.generated_content, scope=publish_scope, fields=selected_fields)
        if session.already_published(locale_id, content_hash):
            logger.info("publish: idempotent no-op for locale=%s (identical content already published)", locale_id)
            all_results.append(
                {
                    "locale": locale_id, "field": None, "result": "already_published",
                    "note": "identical content already published in this session; not resubmitted",
                }
            )
            continue

        field_results = _publish_one_locale(client, resolved, record, scope=publish_scope, fields=selected_fields,
                                            atomic_fields=_atomic_fields)
        all_results.extend(field_results)

        if any(r["result"] in ("posted", "patched") for r in field_results):
            pending_verification[locale_id] = (record, content_hash, field_results)

    if not pending_verification:
        return {"results": all_results, "published": False, "verification": []}
    try:
        after = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    except Exception as exc:  # noqa: BLE001 - an Apple write may already have succeeded
        return {"results": all_results, "published": False, "verification": [],
                "verification_error": _safe_error_message(exc),
                "note": "Apple writes may have succeeded but read-back failed; inspect Apple state before retrying."}
    verification = []
    for locale_id, (record, content_hash, field_results) in pending_verification.items():
        saved = after.get(locale_id)
        content = saved.to_metadata() if saved is not None else None
        before_record = actual.get(locale_id)
        before_content = before_record.to_metadata() if before_record is not None else None
        readback_required = ("name", "description", "keywords", "support_url", "privacy_policy_url")
        missing = [attr for attr in readback_required if content is None or not _has_text(getattr(content, attr))]
        changes = []
        for row in field_results:
            field = row.get("field")
            if row["result"] not in ("posted", "patched") or field is None:
                continue
            value = getattr(content, field) if content is not None else None
            expected = getattr(record.generated_content, field)
            changes.append({"field": field, "before": getattr(before_content, field) if before_content is not None else None,
                            "proposed": expected, "after": value, "matched": value == expected})
        verified = (not missing and bool(changes) and all(c["matched"] for c in changes)
                    and all(r["result"] in ("posted", "patched") for r in field_results))
        verification.append({"locale": locale_id, "ready": verified, "missing_required_fields": missing,
                             "changes": changes})
        if verified:
            record.state = LocaleState.PUBLISHED
            record.existing_content = content
            session.mark_published(locale_id, content_hash)
            context.SESSION_STORE.flush(session_key)
    change_set_id = hashlib.sha256(json.dumps({"app_id": app_id, "platform": platform, "verification": verification},
                                              sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"results": all_results, "change_set_id": change_set_id, "published": bool(verification) and all(v["ready"] for v in verification)
            and all(r["result"] in ("posted", "patched") for r in all_results),
            "verification": verification,
            "note": "Read-back checks required fields and written values; it does not guarantee Apple submission or atomic writes. The change-set ID is a content fingerprint, not a retained snapshot."}


def verify_published(
    *, session_key: str, app_id: str, platform: str, locale_ids: list[str], fields: list[str]
) -> dict[str, Any]:
    """Compare approved session values with a fresh ASC read without changing the session."""
    if not fields or len(fields) != len(set(fields)) or set(fields) - set(_ALL_CONTENT_ATTRS):
        raise validation_error("fields must be a non-empty list of unique supported field names", field_name="fields")
    if not locale_ids or len(locale_ids) != len(set(locale_ids)):
        raise validation_error("locale_ids must be non-empty and unique", field_name="locale_ids")
    session = context.SESSION_STORE.get(session_key)
    if session is None:
        raise asc_state_error(f"no session '{session_key}'", code="NOT_FOUND")
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if not matches_resolved_session(session_key, requested_id=app_id, resolved=resolved, platform=platform):
        raise validation_error("session does not match the resolved app, platform and version; use the session key for the current resolved version", field_name="session_key")
    actual_locales = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    results = []
    for locale in locale_ids:
        record = session.get(locale)
        if record is None or not record.is_approved:
            results.append({"locale": locale, "field": None, "result": "skipped", "error": "no approved record; approve this locale in the matching session before continuing"})
            continue
        actual = actual_locales.get(locale)
        saved = actual.to_metadata() if actual is not None else None
        for field in fields:
            if record.approved_fields is not None and field not in record.approved_fields:
                results.append({"locale": locale, "field": field, "result": "skipped",
                                "error": "field is outside the approved patch"})
                continue
            expected = getattr(record.generated_content, field)
            is_app_info = field in {"name", "subtitle", "privacy_policy_url", "privacy_choices_url", "privacy_policy_text"}
            resource_id = (actual.app_info_localization_id if is_app_info else actual.version_localization_id) if actual is not None else None
            if resource_id is None:
                results.append({"locale": locale, "field": field, "expected": expected, "actual": None,
                                "result": "unverified", "error": "Apple localization is missing"})
                continue
            actual_value = getattr(saved, field) if saved is not None else None
            results.append({"locale": locale, "field": field, "expected": expected, "actual": actual_value,
                            "result": "matched" if actual_value == expected else "mismatch"})
    return {"results": results}


def plan_publish(
    *, session_key: str, app_id: str, platform: str, locale_ids: list[str], fields: list[str]
) -> dict[str, Any]:
    """Preview selected fields against current Apple state without changing the session."""
    if not fields or len(fields) != len(set(fields)) or set(fields) - set(_ALL_CONTENT_ATTRS):
        raise validation_error("fields must be a non-empty list of unique supported field names", field_name="fields")
    if not locale_ids or len(locale_ids) != len(set(locale_ids)):
        raise validation_error("locale_ids must be non-empty and unique", field_name="locale_ids")
    session = context.SESSION_STORE.get(session_key)
    if session is None:
        raise asc_state_error(f"no session '{session_key}'", code="NOT_FOUND")
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if not matches_resolved_session(session_key, requested_id=app_id, resolved=resolved, platform=platform):
        raise validation_error("session does not match the resolved app, platform and version; use the session key for the current resolved version", field_name="session_key")
    actual_locales = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    field_types = {attr: field for field, attr in _FIELD_ATTR.items()}
    results: list[dict[str, Any]] = []
    for locale in locale_ids:
        record = session.get(locale)
        if record is None:
            results.append({"locale": locale, "field": None, "result": "skipped", "reason": "not in session"})
            continue
        actual = actual_locales.get(locale)
        saved = actual.to_metadata() if actual is not None else None
        for field in fields:
            proposed = getattr(record.generated_content, field)
            before = getattr(saved, field) if saved is not None else None
            reason = None
            field_type = field_types.get(field)
            if not _has_text(proposed):
                reason = "empty values cannot be published"
            elif field_type is not None and measured_length(field_type, proposed) > FIELD_LIMITS[field_type].limit:
                reason = "field exceeds its limit"
            elif field in {"description", "keywords", "whats_new", "support_url", "marketing_url"} and not resolved.is_editable:
                reason = "version not editable"
            elif field in {"promotional_text", "support_url", "marketing_url"} and resolved.version_id is None:
                reason = "no version exists"
            results.append({"locale": locale, "field": field, "before": before, "after": proposed,
                            "result": "blocked" if reason else "unchanged" if before == proposed else "change",
                            "reason": reason, "approved": record.is_approved})
    return {"results": results, "version_state": resolved.version_state,
            "note": "Preview only; Apple state may change before publishing. New localizations may require additional fields."}

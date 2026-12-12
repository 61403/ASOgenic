"""Public-safe App Store listing and locale workflow tools."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from asogenic.logging_config import log_tool_call
from asogenic.tools import auth_discovery, field_spec
from asogenic.tools import publish as publish_tools
from asogenic.tools import snapshots as snapshot_tools

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False}


def register_metadata_catalog(server: FastMCP) -> None:
    """Register the App Store listing and locale workflow tool group."""

    @server.tool(name="asogenic_list_apps", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_apps")
    def asogenic_list_apps(cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        """Call this first to find the `app_id` (bundle id) every other tool needs, unless you
        already know it.

        Returns `{"apps": [{bundle_id, name, platforms, primary_locale}, ...], "next_cursor": str |
        None}`. `limit` (default 50, max 200) caps this call's page size; pass the returned
        `next_cursor` back as `cursor` to fetch the next page. `next_cursor` is null once there are
        no more apps."""
        return auth_discovery.list_apps(cursor=cursor, limit=limit)

    @server.tool(name="asogenic_resolve_app", annotations=_READ_ONLY)
    @log_tool_call("asogenic_resolve_app")
    def asogenic_resolve_app(app_id: str, platform: str) -> dict[str, Any]:
        """Resolve appInfo/version IDs and editable state for one app+platform. `app_id` is the
        app's bundle ID. Call this (or asogenic_fetch_source, which does the same resolution) before
        any tool that needs `session_key`.

        Returns `{app_info_id, version_id, is_editable, version_state, session_key}`. `version_id`
        is null if this platform has no app store version yet (a brand-new app) — most release-setup
        writes need one to exist first. `session_key` is opaque — pass it, unmodified, to
        asogenic_get_locale_status/asogenic_approve_locale/asogenic_publish for this app+platform, do
        not construct or parse it yourself."""
        return auth_discovery.resolve_app(app_id=app_id, platform=platform)

    @server.tool(name="asogenic_list_locales", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_locales")
    def asogenic_list_locales(app_id: str, platform: str) -> dict[str, Any]:
        """Locale inventory for an app+platform: which locales are populated vs empty — use this to
        decide which locales still need asogenic_fetch_source + generation + asogenic_publish.

        Returns `{"locales": [{locale, populated, app_info_localization_id,
        version_localization_id}, ...]}` — one entry per locale ASC already has a record for
        (empty/eligible locales this app has never touched aren't listed here;
        asogenic_fetch_source's `eligible_empty_locales` covers those)."""
        return auth_discovery.list_locales(app_id=app_id, platform=platform)

    @server.tool(name="asogenic_fetch_source", annotations=_READ_ONLY)
    @log_tool_call("asogenic_fetch_source")
    def asogenic_fetch_source(app_id: str, platform: str, locale: str) -> dict[str, Any]:
        """Call this first for every locale you're about to generate or edit metadata for — it seeds
        the session cache so asogenic_get_locale_status/asogenic_approve_locale/asogenic_publish work
        right after.

        Returns `{content, localization_ids, next, session_key}`:
        - `content`: the locale's current field values (name/subtitle/description/keywords/etc, or
          null if this locale has never been populated) — the baseline to generate/edit from.
        - `localization_ids`: `{app_info_localization_id, version_localization_id}`, both nullable.
        - `next`: procedural guidance — `publishable_now` (fields you can write right now),
          `needs_new_version` (fields blocked until the version is editable), `editable`,
          `version_state`, `promo_text_publishable`, Apple's `source_locale` (null if unknown),
          requested `target_locale`, `populated_locales`, `eligible_empty_locales`, and warnings.
        - `session_key`: same value as asogenic_resolve_app for this app+platform; pass it to
          asogenic_approve_locale/asogenic_publish."""
        return auth_discovery.fetch_source(app_id=app_id, platform=platform, locale=locale)

    @server.tool(name="asogenic_get_field_spec", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_field_spec")
    def asogenic_get_field_spec(locale: str, fields: list[str] | None = None) -> dict[str, Any]:
        """Per-field limits, byte-vs-character measurement, generable flag, and barred-content
        rules the client's generation must obey — check this before generating name/subtitle/
        description/keywords/etc, not after (asogenic_approve_locale will reject over-limit content,
        but this tells you the limit up front instead of via a rejection round-trip).

        Returns `{locale, fields: {field_name: {limit, is_byte_limit, generable, barred_rules}}}`.
        `fields` defaults to every generable field if omitted."""
        return field_spec.get_field_spec(locale=locale, fields=fields)

    @server.tool(name="asogenic_get_locale_status", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_locale_status")
    def asogenic_get_locale_status(session_key: str) -> dict[str, Any]:
        """Check this to see which locales in a session are still waiting on
        asogenic_approve_locale/asogenic_publish before assuming a batch operation is done.

        Returns `{locale_id: {state, is_approved}, ...}` for every locale
        asogenic_fetch_source has touched in this session. `state` is one of `empty`, `populated`,
        `optedIn`, `approved`, `published`, `failed`. Returns `{}` if the session_key is unknown
        (e.g. never created, or from a different app+platform+version)."""
        return auth_discovery.get_locale_status(session_key=session_key)

    @server.tool(name="asogenic_validate_record", annotations=_READ_ONLY)
    @log_tool_call("asogenic_validate_record")
    def asogenic_validate_record(record: dict[str, Any]) -> dict[str, Any]:
        """Check a generated record before calling asogenic_approve_locale, which will otherwise
        reject it with the same information but no chance to fix it first.

        Returns `{"fields_over_limit": [{field, limit, measured}, ...]}` — empty list means every
        field is within limit."""
        return publish_tools.validate_record(record=record)

    @server.tool(name="asogenic_diff_locale", annotations=_READ_ONLY)
    @log_tool_call("asogenic_diff_locale")
    def asogenic_diff_locale(
        generated: dict[str, Any], existing: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """See exactly what a publish would change before committing to it — useful when `existing`
        (typically asogenic_fetch_source's `content`) came from a real ASC record and you want a
        human-reviewable diff, not just the final text.

        Returns `{field_name: {before, after}, ...}` — only fields that actually differ are
        included; an unchanged field is omitted entirely, not shown as before==after. Pass
        `existing=None` (or omit it) to treat every non-empty field in `generated` as new."""
        return publish_tools.diff_locale(generated=generated, existing=existing)

    @server.tool(
        name="asogenic_approve_locale",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_approve_locale")
    def asogenic_approve_locale(
        session_key: str, locale_id: str, content: dict[str, Any] | None = None,
        patch: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Mark a session's locale record approved, queuing it for asogenic_publish. `content`, if
        given, replaces the record's generated content first (the client's final AI-generated/edited
        text) — this is how the client hands its finished text back, the server never generates
        content itself. `locale_id` is the locale code (e.g. `"en-US"`), not a UUID, even though
        asogenic_fetch_source's response also contains `localization_ids` for the same locale.

        Alternatively `patch` merges non-empty named fields into the current record; it cannot be
        combined with `content`. Publishing a patch requires explicit `fields` contained in that
        patch; broader scopes are rejected for that locale.

        Returns `{"state": "approved"}` on success. Raises a typed error (not silently skipping) if
        the name is empty or any field is over its limit — check asogenic_validate_record first to
        avoid the round-trip. Re-approving an already-approved locale is a no-op — safe to call more
        than once."""
        return publish_tools.approve_locale(session_key=session_key, locale_id=locale_id, content=content, patch=patch)

    @server.tool(name="asogenic_capture_metadata_snapshot", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_capture_metadata_snapshot")
    def asogenic_capture_metadata_snapshot(
        session_key: str, app_id: str, platform: str, locale_ids: list[str], fields: list[str],
        confirm: bool, retention_days: int = 90,
    ) -> dict[str, Any]:
        """Save a fresh Apple baseline and approved targets for selected fields. Ask the user before
        setting confirm=true. This only captures state: it does not publish, record an outcome, or
        guarantee a future rollback. Hosted snapshots are encrypted and tenant-scoped; local snapshots
        are private files. Retention is 1–365 days; explicitly purge expired files to remove them."""
        return snapshot_tools.capture_metadata_snapshot(
            session_key=session_key, app_id=app_id, platform=platform, locale_ids=locale_ids,
            fields=fields, confirm=confirm, retention_days=retention_days,
        )

    @server.tool(name="asogenic_publish_metadata_snapshot", annotations={"readOnlyHint": False, "destructiveHint": True})
    @log_tool_call("asogenic_publish_metadata_snapshot")
    def asogenic_publish_metadata_snapshot(
        snapshot_id: str, session_key: str, confirm: bool, retention_days: int = 90,
        allow_nonatomic: bool = False, allow_irreversible: bool = False,
    ) -> dict[str, Any]:
        """After explicit confirmation, compare the saved baseline and approved fields against
        current state and publish only if they match. Saves a pending record before writing and an
        outcome/read-back receipt afterward. By default, rejects a locale that spans both Apple
        resources; `allow_nonatomic=true` explicitly permits partial writes. Unrestorable prior
        values require explicit `allow_irreversible=true`. Concurrent edits and interrupted
        requests still require inspection; check every per-field result and read-back."""
        return snapshot_tools.publish_metadata_snapshot(
            snapshot_id=snapshot_id, session_key=session_key, confirm=confirm, retention_days=retention_days,
            allow_nonatomic=allow_nonatomic, allow_irreversible=allow_irreversible,
        )

    @server.tool(name="asogenic_plan_metadata_rollback", annotations=_READ_ONLY)
    @log_tool_call("asogenic_plan_metadata_rollback")
    def asogenic_plan_metadata_rollback(receipt_id: str) -> dict[str, Any]:
        """Preview restoration from a publish receipt against current Apple state. Only successful,
        verified, unchanged fields can be restored. Empty subtitle, privacy URL, marketing URL, and promotional
        text are restored with explicit null; other empty or missing fields remain blocked. No writes occur."""
        return snapshot_tools.plan_metadata_rollback(receipt_id=receipt_id)

    @server.tool(name="asogenic_rollback_metadata_snapshot", annotations={"readOnlyHint": False, "destructiveHint": True})
    @log_tool_call("asogenic_rollback_metadata_snapshot")
    def asogenic_rollback_metadata_snapshot(
        receipt_id: str, selections: dict[str, list[str]], confirm: bool, retention_days: int = 90
    ) -> dict[str, Any]:
        """With explicit confirmation, restore selected eligible fields from a verified publish
        receipt. Rechecks current Apple values, saves pending and outcome records, and reads back.
        Apple offers no atomic compare-and-swap; concurrent edits and partial writes remain possible."""
        return snapshot_tools.rollback_metadata_snapshot(
            receipt_id=receipt_id, selections=selections, confirm=confirm, retention_days=retention_days
        )

    @server.tool(name="asogenic_get_metadata_snapshot", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_metadata_snapshot")
    def asogenic_get_metadata_snapshot(snapshot_id: str) -> dict[str, Any]:
        """Read one unexpired snapshot belonging to the current tenant."""
        return snapshot_tools.get_metadata_snapshot(snapshot_id=snapshot_id)

    @server.tool(name="asogenic_list_metadata_snapshots", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_metadata_snapshots")
    def asogenic_list_metadata_snapshots() -> dict[str, Any]:
        """List snapshot IDs and expiry dates for the current tenant."""
        return snapshot_tools.list_metadata_snapshots()

    @server.tool(name="asogenic_delete_metadata_snapshot", annotations={"readOnlyHint": False, "destructiveHint": True})
    @log_tool_call("asogenic_delete_metadata_snapshot")
    def asogenic_delete_metadata_snapshot(snapshot_id: str, confirm: bool) -> dict[str, Any]:
        """Delete one snapshot after explicit user confirmation."""
        return snapshot_tools.delete_metadata_snapshot(snapshot_id=snapshot_id, confirm=confirm)

    @server.tool(name="asogenic_purge_expired_metadata_snapshots", annotations={"readOnlyHint": False, "destructiveHint": True})
    @log_tool_call("asogenic_purge_expired_metadata_snapshots")
    def asogenic_purge_expired_metadata_snapshots() -> dict[str, Any]:
        """Permanently remove expired metadata snapshots belonging to the current tenant."""
        return snapshot_tools.purge_expired_metadata_snapshots()

    @server.tool(name="asogenic_plan_metadata_publish", annotations=_READ_ONLY)
    @log_tool_call("asogenic_plan_metadata_publish")
    def asogenic_plan_metadata_publish(
        session_key: str, app_id: str, platform: str, locale_ids: list[str], fields: list[str]
    ) -> dict[str, Any]:
        """Preview exactly selected session fields against current App Store Connect values.
        Reports changes, unchanged values, and mechanically blocked fields without altering the
        session or Apple. Apple state can change after this preview; it is not a write reservation."""
        return publish_tools.plan_publish(
            session_key=session_key, app_id=app_id, platform=platform, locale_ids=locale_ids, fields=fields
        )

    @server.tool(name="asogenic_verify_published", annotations=_READ_ONLY)
    @log_tool_call("asogenic_verify_published")
    def asogenic_verify_published(
        session_key: str, app_id: str, platform: str, locale_ids: list[str], fields: list[str]
    ) -> dict[str, Any]:
        """Compare approved locale values with a fresh App Store Connect read, without changing
        the session. Inspect each matched, mismatch, skipped, or unverified field result.
        A match reflects current Apple state; it does not prove that a particular write caused it."""
        return publish_tools.verify_published(
            session_key=session_key, app_id=app_id, platform=platform, locale_ids=locale_ids, fields=fields
        )

    @server.tool(
        name="asogenic_publish",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    )
    @log_tool_call("asogenic_publish")
    def asogenic_publish(
        session_key: str, app_id: str, platform: str, locale_ids: list[str], scope: str = "all",
        fields: list[str] | None = None, dry_run: bool = False, retention_days: int = 90,
        confirm_retention: bool = False, allow_nonatomic: bool = False, allow_irreversible: bool = False,
    ) -> dict[str, Any]:
        """Publish approved App Store metadata with durable before/after audit records.

        `dry_run=true` previews exact fields without saving a snapshot or writing Apple data.
        For a real call, ask the user to confirm snapshot retention and set `confirm_retention=true`.
        The call retains encrypted, tenant-scoped baselines and receipts for `retention_days`
        (1–365, default 90); local deployments use private local storage. The call captures all
        baselines before writing, checks required fields, reads results back and returns receipt
        IDs usable with asogenic_plan_metadata_rollback and asogenic_rollback_metadata_snapshot.
        A locale spanning app-info and version fields is blocked by default; after user approval,
        `allow_nonatomic=true` permits separate writes that can partially succeed. Writes are not
        transactional with Apple, which provides no compare-and-swap; some changes, including new
        localizations, may not be safely reversible. Those are blocked unless the user explicitly
        accepts `allow_irreversible=true`. Inspect per-field outcomes and rollback eligibility.
        `fields` selects exact non-empty fields and cannot be combined with a non-default scope.
        """
        return snapshot_tools.publish_with_audit(
            session_key=session_key, app_id=app_id, platform=platform, locale_ids=locale_ids,
            scope=scope, fields=fields, dry_run=dry_run, retention_days=retention_days,
            confirm_retention=confirm_retention, allow_nonatomic=allow_nonatomic,
            allow_irreversible=allow_irreversible,
        )

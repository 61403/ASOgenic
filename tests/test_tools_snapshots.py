from unittest.mock import Mock

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.models.metadata import (
    ASCLocalizationData,
    LocaleState,
    LocalizationRecord,
    MetadataLocalization,
)
from asogenic.session import session_key
from asogenic.tools import snapshots


@pytest.fixture(autouse=True)
def local_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("ASOGENIC_LOCAL_STATE_DIR", str(tmp_path))
    context.configure_runtime(context.LocalRuntime())
    context.reset_session_store()
    context.reset_asc_client()
    yield
    context.reset_asc_client()
    context.reset_session_store()
    context.configure_runtime(context.LocalRuntime())


def test_capture_is_explicit_reads_fresh_and_roundtrips():
    key = session_key(bundle_id="com.example.app", platform="IOS", version_id="v1")
    session = context.SESSION_STORE.get_or_create(key)
    session.put(LocalizationRecord(id="en-US", display_name="English", existing_content=None,
                                  app_info_localization_id="old", version_localization_id="old-v",
                                  generated_content=MetadataLocalization(name="New", keywords="new"),
                                  state=LocaleState.APPROVED, is_approved=True, approved_fields=["name"]))
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1")
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="current", version_localization_id="current-v", name="Old")}
    context.set_asc_client(client)
    args = {"session_key": key, "app_id": "com.example.app", "platform": "IOS",
            "locale_ids": ["en-US"], "fields": ["name"]}
    with pytest.raises(ASOgenicError, match="confirmation"):
        snapshots.capture_metadata_snapshot(**args, confirm=False)
    client.resolve_app.assert_not_called()
    result = snapshots.capture_metadata_snapshot(**args, confirm=True, retention_days=30)
    snapshot_id = result["snapshot_id"]
    actual = result["snapshot"]["localizations"]["en-US"]
    assert actual["app_info_localization_id"] == "current"
    assert actual["before"] == {"name": "Old"}
    assert actual["proposed"] == {"name": "New"}
    assert snapshots.get_metadata_snapshot(snapshot_id=snapshot_id)["snapshot"] == result["snapshot"]
    assert snapshots.list_metadata_snapshots()["snapshots"][0]["id"] == snapshot_id
    with pytest.raises(ASOgenicError):
        snapshots.delete_metadata_snapshot(snapshot_id=snapshot_id, confirm=False)
    assert snapshots.delete_metadata_snapshot(snapshot_id=snapshot_id, confirm=True)["deleted"]
    with pytest.raises(ASOgenicError, match="not found"):
        snapshots.get_metadata_snapshot(snapshot_id=snapshot_id)
    client.update_app_info_localization.assert_not_called()


def test_capture_rejects_out_of_scope_and_mismatched_session():
    key = "wrong"
    session = context.SESSION_STORE.get_or_create(key)
    session.put(LocalizationRecord(id="en-US", display_name="English", existing_content=None,
                                  app_info_localization_id=None, version_localization_id=None,
                                  generated_content=MetadataLocalization(name="New"), state=LocaleState.APPROVED,
                                  is_approved=True, approved_fields=["name"]))
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1")
    context.set_asc_client(client)
    with pytest.raises(ASOgenicError, match="exceed"):
        snapshots.capture_metadata_snapshot(session_key=key, app_id="app", platform="IOS", locale_ids=["en-US"],
                                            fields=["name", "keywords"], confirm=True)
    client.resolve_app.assert_not_called()
    with pytest.raises(ASOgenicError, match="does not match"):
        snapshots.capture_metadata_snapshot(session_key=key, app_id="app", platform="IOS", locale_ids=["en-US"],
                                            fields=["name"], confirm=True)
    client.fetch_all_localizations.assert_not_called()


def _setup_publish():
    key = session_key(bundle_id="com.example.app", platform="IOS", version_id="v1")
    session = context.SESSION_STORE.get_or_create(key)
    session.put(LocalizationRecord(id="en-US", display_name="English", existing_content=None,
                                  app_info_localization_id="ai", version_localization_id="vi",
                                  generated_content=MetadataLocalization(name="New"), state=LocaleState.APPROVED,
                                  is_approved=True, approved_fields=["name"]))
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1", is_editable=True)
    state = {"name": "Old"}
    client.fetch_all_localizations.side_effect = lambda *_: {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="ai", version_localization_id="vi", name=state["name"],
        description="Description", keywords="keywords", support_url="https://example.com/support",
        privacy_policy_url="https://example.com/privacy")}
    client.update_app_info_localization.side_effect = lambda _id, **values: state.update(values)
    context.set_asc_client(client)
    captured = snapshots.capture_metadata_snapshot(session_key=key, app_id="com.example.app", platform="IOS",
                                                    locale_ids=["en-US"], fields=["name"], confirm=True)
    return key, state, client, captured["snapshot_id"]


def test_publish_snapshot_checks_baseline_records_outcome_and_readback():
    key, state, client, snapshot_id = _setup_publish()
    with pytest.raises(ASOgenicError, match="confirmation"):
        snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=False)
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    assert state["name"] == "New"
    assert result["published"]
    assert result["after"]["en-US"]["name"] == "New"
    receipt = snapshots.get_metadata_snapshot(snapshot_id=result["receipt_id"])["snapshot"]
    assert receipt["outcome"]["results"][0]["result"] == "patched"
    assert receipt["baseline"]["localizations"]["en-US"]["before"]["name"] == "Old"
    assert snapshots.get_metadata_snapshot(snapshot_id=result["pending_id"])["snapshot"]["kind"] == "metadata_publish_pending"
    client.update_app_info_localization.assert_called_once_with("ai", name="New")


def test_publish_snapshot_blocks_change_during_final_preflight():
    key, state, client, snapshot_id = _setup_publish()
    previous = client.fetch_all_localizations.side_effect
    calls = 0

    def changed_on_final_read(*args):
        nonlocal calls
        calls += 1
        if calls == 3:
            state["name"] = "Concurrent edit"
        return previous(*args)

    client.fetch_all_localizations.side_effect = changed_on_final_read
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    assert not result["published"]
    assert result["outcome"]["results"][0]["error"] == "Apple baseline changed before write"
    client.update_app_info_localization.assert_not_called()


def test_publish_snapshot_refuses_changed_apple_state():
    key, state, client, snapshot_id = _setup_publish()
    state["name"] = "Another editor"
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    assert not result["published"]
    assert result["conflicts"][0]["reason"] == "Apple baseline changed"
    client.update_app_info_localization.assert_not_called()
    assert len(snapshots.list_metadata_snapshots()["snapshots"]) == 1


def test_publish_snapshot_preserves_pending_record_if_readback_fails():
    key, _, client, snapshot_id = _setup_publish()
    original = client.fetch_all_localizations.side_effect
    calls = 0

    def fail_after_write(*args):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise RuntimeError("network failure")
        return original(*args)

    client.fetch_all_localizations.side_effect = fail_after_write
    with pytest.raises(ASOgenicError) as error:
        snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    assert error.value.code == "PUBLISH_OUTCOME_UNKNOWN"
    pending = snapshots.get_metadata_snapshot(snapshot_id=error.value.detail["pending_id"])["snapshot"]
    assert pending["kind"] == "metadata_publish_pending"
    client.update_app_info_localization.assert_called_once()


def test_rollback_plan_requires_successful_verified_write_and_unchanged_state():
    key, state, client, snapshot_id = _setup_publish()
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    plan = snapshots.plan_metadata_rollback(receipt_id=result["receipt_id"])
    assert plan["results"][0]["result"] == "ready"
    assert plan["results"][0]["restore"] == "Old"
    state["name"] = "Different editor"
    plan = snapshots.plan_metadata_rollback(receipt_id=result["receipt_id"])
    assert plan["results"][0]["result"] == "blocked"
    assert "changed" in plan["results"][0]["reason"]
    client.update_app_info_localization.assert_called_once()


def test_rollback_restores_verified_selection_and_invalidates_session():
    key, state, client, snapshot_id = _setup_publish()
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    with pytest.raises(ASOgenicError, match="confirmation"):
        snapshots.rollback_metadata_snapshot(receipt_id=result["receipt_id"], selections={"en-US": ["name"]},
                                             confirm=False)
    restored = snapshots.rollback_metadata_snapshot(receipt_id=result["receipt_id"],
                                                     selections={"en-US": ["name"]}, confirm=True)
    assert state["name"] == "Old"
    assert restored["outcome"][0]["result"] == "patched"
    assert restored["after"]["en-US"]["name"] == "Old"
    assert not context.SESSION_STORE.get(key).get("en-US").is_approved
    assert snapshots.get_metadata_snapshot(snapshot_id=restored["audit_id"])["snapshot"]["kind"] == "metadata_rollback_receipt"
    assert client.update_app_info_localization.call_count == 2


def test_rollback_refuses_conflict_and_foreign_selection():
    key, state, client, snapshot_id = _setup_publish()
    published = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    with pytest.raises(ASOgenicError, match="outside"):
        snapshots.rollback_metadata_snapshot(receipt_id=published["receipt_id"],
                                             selections={"en-US": ["keywords"]}, confirm=True)
    state["name"] = "Someone else"
    result = snapshots.rollback_metadata_snapshot(receipt_id=published["receipt_id"],
                                                   selections={"en-US": ["name"]}, confirm=True)
    assert not result["rolled_back"]
    assert state["name"] == "Someone else"
    client.update_app_info_localization.assert_called_once()


def test_rollback_blocks_empty_original_value():
    key, state, _, snapshot_id = _setup_publish()
    store = context.get_snapshot_store()
    baseline = store.load(snapshot_id)
    baseline["localizations"]["en-US"]["before"]["name"] = ""
    snapshot_id = store.create(baseline, retention_days=1)
    state["name"] = ""
    receipt = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True, allow_irreversible=True)
    plan = snapshots.plan_metadata_rollback(receipt_id=receipt["receipt_id"])
    assert plan["results"][0]["result"] == "blocked"
    assert "empty" in plan["results"][0]["reason"]


def test_rollback_catches_change_at_last_read():
    key, state, client, snapshot_id = _setup_publish()
    published = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    previous = client.fetch_all_localizations.side_effect
    count = 0

    def concurrent_edit(*args):
        nonlocal count
        count += 1
        if count == 3:
            state["name"] = "Concurrent editor"
        return previous(*args)

    client.fetch_all_localizations.side_effect = concurrent_edit
    result = snapshots.rollback_metadata_snapshot(receipt_id=published["receipt_id"],
                                                   selections={"en-US": ["name"]}, confirm=True)
    assert result["outcome"][0]["result"] == "skipped"
    assert "changed" in result["outcome"][0]["error"]
    assert state["name"] == "Concurrent editor"
    client.update_app_info_localization.assert_called_once()


def test_publish_snapshot_rechecks_immediately_before_write():
    key, state, client, snapshot_id = _setup_publish()
    previous = client.fetch_all_localizations.side_effect
    calls = 0

    def concurrent_edit(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            state["name"] = "Concurrent editor"
        return previous(*args)

    client.fetch_all_localizations.side_effect = concurrent_edit
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    assert not result["published"]
    assert result["outcome"]["results"][0]["result"] == "skipped"
    assert state["name"] == "Concurrent editor"
    client.update_app_info_localization.assert_not_called()


@pytest.mark.parametrize("field,resource,resource_id,api_field", [
    ("subtitle", "appInfoLocalizations", "ai", "subtitle"),
    ("privacy_policy_url", "appInfoLocalizations", "ai", "privacyPolicyUrl"),
    ("promotional_text", "appStoreVersionLocalizations", "vi", "promotionalText"),
    ("marketing_url", "appStoreVersionLocalizations", "vi", "marketingUrl"),
])
def test_rollback_can_clear_supported_empty_prior_fields(field, resource, resource_id, api_field):
    baseline = {"app_id": "com.example.app", "platform": "IOS", "app_info_id": "info", "version_id": "v1",
                "fields": [field], "localizations": {"en-US": {"app_info_localization_id": "ai",
                    "version_localization_id": "vi", "before": {field: ""}, "proposed": {field: "New"}}}}
    store = context.get_snapshot_store()
    receipt = {"kind": "metadata_publish_receipt", "schema_version": 1, "baseline": baseline,
               "outcome": {"results": [{"locale": "en-US", "field": field, "result": "patched"}]},
               "after": {"en-US": {field: "New"}}}
    receipt_id = store.create(receipt, retention_days=1)
    state = {field: "New"}
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1", is_editable=True)
    client.fetch_all_localizations.side_effect = lambda *_: {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="ai", version_localization_id="vi", **state)}
    client.update_resource.side_effect = lambda *_args, **_kwargs: state.update({field: ""})
    context.set_asc_client(client)
    plan = snapshots.plan_metadata_rollback(receipt_id=receipt_id)
    assert plan["results"][0]["action"] == "clear"
    assert plan["results"][0]["result"] == "ready"
    result = snapshots.rollback_metadata_snapshot(receipt_id=receipt_id, selections={"en-US": [field]}, confirm=True)
    client.update_resource.assert_called_once_with(resource, resource_id, attributes={api_field: None})
    assert result["outcome"][0]["action"] == "clear"
    assert result["after"]["en-US"][field] == ""


def test_rollback_blocks_changed_localization_id():
    key, _, client, snapshot_id = _setup_publish()
    result = snapshots.publish_metadata_snapshot(snapshot_id=snapshot_id, session_key=key, confirm=True)
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="different", version_localization_id="vi", name="New")}
    client.fetch_all_localizations.side_effect = None
    plan = snapshots.plan_metadata_rollback(receipt_id=result["receipt_id"])
    assert plan["results"][0]["result"] == "blocked"
    assert "identity changed" in plan["results"][0]["reason"]


def test_late_rollback_conflict_reports_every_selected_field():
    fields = ["name", "subtitle"]
    baseline = {"app_id": "com.example.app", "platform": "IOS", "app_info_id": "info", "version_id": "v1",
                "fields": fields, "localizations": {"en-US": {"app_info_localization_id": "ai",
                    "version_localization_id": "vi", "before": {"name": "Old", "subtitle": "Old subtitle"},
                    "proposed": {"name": "New", "subtitle": "New subtitle"}}}}
    receipt = {"kind": "metadata_publish_receipt", "schema_version": 1, "baseline": baseline,
               "outcome": {"results": [{"locale": "en-US", "field": field, "result": "patched"} for field in fields]},
               "after": {"en-US": {"name": "New", "subtitle": "New subtitle"}}}
    receipt_id = context.get_snapshot_store().create(receipt, retention_days=1)
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1", is_editable=True)
    reads = 0

    def read(*args):
        nonlocal reads
        reads += 1
        return {"en-US": ASCLocalizationData(locale="en-US", app_info_localization_id="ai", version_localization_id="vi",
            name="New" if reads == 1 else "Concurrent", subtitle="New subtitle")}

    client.fetch_all_localizations.side_effect = read
    context.set_asc_client(client)
    result = snapshots.rollback_metadata_snapshot(receipt_id=receipt_id, selections={"en-US": fields}, confirm=True)
    outcomes = {row["field"]: row for row in result["outcome"]}
    assert set(outcomes) == set(fields)
    assert all(row["result"] == "skipped" for row in outcomes.values())
    assert "changed" in outcomes["name"]["error"]
    assert "another selected field" in outcomes["subtitle"]["error"]
    client.update_app_info_localization.assert_not_called()


def test_rollback_refuses_marketing_url_when_version_not_editable():
    baseline = {"app_id": "com.example.app", "platform": "IOS", "app_info_id": "info", "version_id": "v1",
                "fields": ["marketing_url"], "localizations": {"en-US": {"app_info_localization_id": "ai",
                    "version_localization_id": "vi", "before": {"marketing_url": ""},
                    "proposed": {"marketing_url": "https://example.com"}}}}
    receipt_id = context.get_snapshot_store().create({"kind": "metadata_publish_receipt", "schema_version": 1,
        "baseline": baseline, "outcome": {"results": [{"locale": "en-US", "field": "marketing_url", "result": "patched"}]},
        "after": {"en-US": {"marketing_url": "https://example.com"}}}, retention_days=1)
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1", is_editable=False)
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData(locale="en-US",
        app_info_localization_id="ai", version_localization_id="vi", marketing_url="https://example.com")}
    context.set_asc_client(client)
    plan = snapshots.plan_metadata_rollback(receipt_id=receipt_id)
    assert plan["results"][0]["result"] == "blocked"
    assert plan["results"][0]["reason"] == "version not editable"
    assert not snapshots.rollback_metadata_snapshot(receipt_id=receipt_id, selections={"en-US": ["marketing_url"]},
                                                     confirm=True)["rolled_back"]
    client.update_resource.assert_not_called()


def test_public_publish_auto_saves_recoverable_before_after_receipt():
    key, state, client, _ = _setup_publish()
    client.resolve_app.return_value.version_state = "PREPARE_FOR_SUBMISSION"
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                          locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert result["published"] is True and state["name"] == "New"
    assert result["version_state_before"] == result["version_state_after"] == "PREPARE_FOR_SUBMISSION"
    assert context.SESSION_STORE.get(key).get("en-US").existing_content.name == "New"
    audit = result["audits"][0]
    assert audit["verified"] and audit["receipt_id"] and audit["pending_id"]
    assert result["change_set_id"] == audit["receipt_id"] == audit["change_set_id"]
    assert audit["changes"] == [{"field": "name", "before": "Old", "proposed": "New", "after": "New"}]
    plan = snapshots.plan_metadata_rollback(receipt_id=audit["receipt_id"])
    assert plan["results"][0]["result"] == "ready" and plan["results"][0]["restore"] == "Old"
    assert client.update_app_info_localization.call_count == 1


def test_public_publish_dry_run_does_not_save_or_write():
    key, state, client, _ = _setup_publish()
    before_count = len(snapshots.list_metadata_snapshots()["snapshots"])
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                          locale_ids=["en-US"], fields=["name"], dry_run=True)
    assert result["dry_run"] and not result["published"]
    assert result["results"][0]["before"] == "Old" and result["results"][0]["after"] == "New"
    assert len(snapshots.list_metadata_snapshots()["snapshots"]) == before_count
    assert state["name"] == "Old"
    client.update_app_info_localization.assert_not_called()


def test_public_publish_stops_before_writes_if_snapshot_storage_fails(monkeypatch):
    key, state, client, _ = _setup_publish()
    store = context.get_snapshot_store()
    monkeypatch.setattr(context, "get_snapshot_store", lambda: store)
    monkeypatch.setattr(store, "create", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("storage unavailable")))
    with pytest.raises(OSError):
        snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                     locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert state["name"] == "Old"
    client.update_app_info_localization.assert_not_called()


def test_public_publish_captures_every_locale_before_first_write(monkeypatch):
    key, state, client, _ = _setup_publish()
    session = context.SESSION_STORE.get(key)
    session.put(LocalizationRecord(id="fr-FR", display_name="French", existing_content=None,
        app_info_localization_id="ai-fr", version_localization_id="vi-fr", generated_content=MetadataLocalization(name="Nouveau"),
        state=LocaleState.APPROVED, is_approved=True, approved_fields=["name"]))
    previous_fetch = client.fetch_all_localizations.side_effect
    def both(*args):
        values = previous_fetch(*args)
        values["fr-FR"] = ASCLocalizationData(locale="fr-FR", app_info_localization_id="ai-fr", version_localization_id="vi-fr",
            name="Ancien", description="Description", keywords="mots", support_url="https://example.com/support",
            privacy_policy_url="https://example.com/privacy")
        return values
    client.fetch_all_localizations.side_effect = both
    store = context.get_snapshot_store()
    original_create = store.create
    count = 0
    def fail_second(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("disk full")
        return original_create(*args, **kwargs)
    monkeypatch.setattr(context, "get_snapshot_store", lambda: store)
    monkeypatch.setattr(store, "create", fail_second)
    with pytest.raises(OSError, match="disk full"):
        snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                    locale_ids=["en-US", "fr-FR"], fields=["name"], confirm_retention=True)
    assert state["name"] == "Old"
    client.update_app_info_localization.assert_not_called()


async def test_mcp_publish_routes_through_audit_and_returns_receipt():
    from fastmcp import Client

    from asogenic.local_server import create_local_mcp
    mcp = await create_local_mcp()
    key, state, _, _ = _setup_publish()
    async with Client(mcp) as client:
        result = await client.call_tool("asogenic_publish", {"session_key": key, "app_id": "com.example.app",
            "platform": "IOS", "locale_ids": ["en-US"], "fields": ["name"], "confirm_retention": True})
    assert result.data["published"] is True and state["name"] == "New"
    assert result.data["audits"][0]["receipt_id"]


def test_public_publish_does_not_report_success_if_required_field_disappears():
    key, state, client, _ = _setup_publish()
    def current(*args):
        return {"en-US": ASCLocalizationData(locale="en-US", app_info_localization_id="ai", version_localization_id="vi",
            name=state["name"], description="Description", keywords="keywords",
            support_url="" if state["name"] == "New" else "https://example.com/support",
            privacy_policy_url="https://example.com/privacy")}
    client.fetch_all_localizations.side_effect = current
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                          locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert result["published"] is False
    assert result["audits"][0]["verified"] is False
    assert result["audits"][0]["missing_required_fields"] == ["support_url"]
    assert result["audits"][0]["receipt_id"]


def test_public_publish_requires_explicit_retention_confirmation():
    key, state, client, _ = _setup_publish()
    with pytest.raises(ASOgenicError, match="confirmation"):
        snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS", locale_ids=["en-US"], fields=["name"])
    assert state["name"] == "Old"
    client.update_app_info_localization.assert_not_called()


def test_public_publish_rechecks_idempotency_after_apple_changes():
    key, state, client, _ = _setup_publish()
    first = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                         locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert first["published"] and state["name"] == "New"
    state["name"] = "Changed externally"
    second = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                          locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert not second["published"] and second["conflicts"][0]["current"] == "Changed externally"
    assert client.update_app_info_localization.call_count == 1
    context.SESSION_STORE.get(key).get("en-US").existing_content.name = "Changed externally"
    reviewed = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
                                            locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert reviewed["published"] and state["name"] == "New"
    assert client.update_app_info_localization.call_count == 2


def test_public_publish_blocks_cross_resource_writes_by_default():
    key, state, client, _ = _setup_publish()
    record = context.SESSION_STORE.get(key).get("en-US")
    record.generated_content.description = "New description"
    record.approved_fields = ["name", "description"]
    before_count = len(snapshots.list_metadata_snapshots()["snapshots"])
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name", "description"], confirm_retention=True)
    assert result["published"] is False and result["requires_nonatomic_override"] is True
    assert result["cross_resource_locales"] == ["en-US"]
    assert len(snapshots.list_metadata_snapshots()["snapshots"]) == before_count
    assert state["name"] == "Old"
    client.update_app_info_localization.assert_not_called()
    client.update_app_store_version_localization.assert_not_called()


def test_public_publish_allows_cross_resource_only_with_explicit_override():
    key, state, client, _ = _setup_publish()
    state["description"] = "Description"
    record = context.SESSION_STORE.get(key).get("en-US")
    record.generated_content.description = "New description"
    record.approved_fields = ["name", "description"]
    client.fetch_all_localizations.side_effect = lambda *_: {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="ai", version_localization_id="vi", name=state["name"],
        description=state["description"], keywords="keywords", support_url="https://example.com/support",
        privacy_policy_url="https://example.com/privacy")}
    client.update_app_store_version_localization.side_effect = lambda _id, **values: state.update(values)
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name", "description"], confirm_retention=True, allow_nonatomic=True)
    assert result["published"] and state["name"] == "New" and state["description"] == "New description"
    assert result["audits"][0]["receipt_id"]


def test_snapshot_publish_blocks_cross_resource_before_pending_record():
    key, _, client, _ = _setup_publish()
    record = context.SESSION_STORE.get(key).get("en-US")
    record.generated_content.description = "New description"
    record.approved_fields = ["name", "description"]
    baseline = snapshots.capture_metadata_snapshot(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name", "description"], confirm=True)
    result = snapshots.publish_metadata_snapshot(snapshot_id=baseline["snapshot_id"], session_key=key, confirm=True)
    assert not result["published"] and result["requires_nonatomic_override"]
    client.update_app_info_localization.assert_not_called()
    client.update_app_store_version_localization.assert_not_called()


def test_strict_publish_ignores_unchanged_fields_from_other_resource():
    key, state, client, _ = _setup_publish()
    state["description"] = "Description"
    record = context.SESSION_STORE.get(key).get("en-US")
    record.generated_content.name = "Old"
    record.generated_content.description = "New description"
    record.approved_fields = ["name", "description"]
    client.fetch_all_localizations.side_effect = lambda *_: {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="ai", version_localization_id="vi", name=state["name"],
        description=state["description"], keywords="keywords", support_url="https://example.com/support",
        privacy_policy_url="https://example.com/privacy")}
    client.update_app_store_version_localization.side_effect = lambda _id, **values: state.update(values)
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name", "description"], confirm_retention=True)
    assert result["published"] and state["description"] == "New description"
    assert any(row["field"] == "name" and row["result"] == "unchanged" for row in result["results"])
    client.update_app_info_localization.assert_not_called()


def test_public_publish_detects_change_between_preview_and_baseline(monkeypatch):
    key, state, client, _ = _setup_publish()
    original = client.fetch_all_localizations.side_effect
    count = 0
    def changed(*args):
        nonlocal count
        count += 1
        if count == 3:
            state["name"] = "Changed externally"
        return original(*args)
    client.fetch_all_localizations.side_effect = changed
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert not result["published"] and result["conflicts"][0]["reason"] == "Apple value changed after preview"
    client.update_app_info_localization.assert_not_called()


def test_public_publish_blocks_fields_changed_since_source_review():
    key, state, client, _ = _setup_publish()
    record = context.SESSION_STORE.get(key).get("en-US")
    record.existing_content = MetadataLocalization(name="Original review")
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert not result["published"] and result["conflicts"][0]["reviewed"] == "Original review"
    assert result["conflicts"][0]["current"] == "Old"
    assert state["name"] == "Old"
    client.update_app_info_localization.assert_not_called()


def test_public_publish_blocks_unrestorable_prior_value_unless_explicitly_allowed():
    key, state, client, _ = _setup_publish()
    state["name"] = ""
    preview = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name"], dry_run=True)
    assert preview["requires_irreversible_override"] and preview["irreversible_fields"][0]["field"] == "name"
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name"], confirm_retention=True)
    assert not result["published"] and result["requires_irreversible_override"]
    assert result["conflicts"][0]["field"] == "name"
    client.update_app_info_localization.assert_not_called()
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["name"], confirm_retention=True, allow_irreversible=True)
    assert result["published"] and state["name"] == "New"
    assert snapshots.plan_metadata_rollback(receipt_id=result["audits"][0]["receipt_id"])["results"][0]["result"] == "blocked"


def test_blank_required_privacy_url_is_not_treated_as_safe_automatic_rollback():
    key, _, client, _ = _setup_publish()
    record = context.SESSION_STORE.get(key).get("en-US")
    record.generated_content.privacy_policy_url = "https://example.com/privacy"
    record.approved_fields = ["privacy_policy_url"]
    client.fetch_all_localizations.side_effect = lambda *_: {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="ai", version_localization_id="vi", name="Old",
        description="Description", keywords="keywords", support_url="https://example.com/support", privacy_policy_url="")}
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=["en-US"], fields=["privacy_policy_url"], confirm_retention=True)
    assert not result["published"] and result["requires_irreversible_override"]
    assert result["conflicts"][0]["field"] == "privacy_policy_url"
    client.update_app_info_localization.assert_not_called()


async def test_prepare_metadata_preserves_approved_session_draft(monkeypatch):
    from fastmcp import Client, FastMCP
    from asogenic.core_catalog import register_aso_catalog
    from asogenic.tools import aso, readiness

    key, _, client, _ = _setup_publish()
    client.resolve_app.return_value.primary_locale = "en-US"
    client.resolve_app.return_value.version_state = "PREPARE_FOR_SUBMISSION"
    record = context.SESSION_STORE.get(key).get("en-US")
    assert record.is_approved and record.generated_content.name == "New"

    async def optimize(**kwargs):
        return {"name": "Suggested", "subtitle": "", "keywords": "new"}

    monkeypatch.setattr(aso, "optimize_source_search", optimize)
    monkeypatch.setattr(readiness, "get_release_readiness", lambda **kwargs: {"ready": False})
    server = FastMCP("prepare-test")
    register_aso_catalog(server)
    async with Client(server) as mcp:
        result = await mcp.call_tool("asogenic_prepare_app_store_metadata", {
            "app_id": "com.example.app", "platform": "IOS", "locale": "en-US", "seeds": ["example"]})
    assert result.data["draft"]["name"] == "Suggested"
    current = context.SESSION_STORE.get(key).get("en-US")
    assert current is record and current.is_approved and current.generated_content.name == "New"


def test_partial_publish_preserves_prior_receipts_and_unattempted_baselines(monkeypatch):
    from asogenic.errors import asc_state_error

    key = session_key(bundle_id="com.example.app", platform="IOS", version_id="v1")
    session = context.SESSION_STORE.get_or_create(key)
    state = {"en-US": "Old EN", "fr-FR": "Old FR", "de-DE": "Old DE"}
    for locale in state:
        session.put(LocalizationRecord(id=locale, display_name=locale, existing_content=None,
            app_info_localization_id="ai-"+locale, version_localization_id="vi-"+locale,
            generated_content=MetadataLocalization(name="New "+locale), state=LocaleState.APPROVED,
            is_approved=True, approved_fields=["name"]))
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1", is_editable=True,
                                           version_state="PREPARE_FOR_SUBMISSION")
    client.fetch_all_localizations.side_effect = lambda *_: {locale: ASCLocalizationData(
        locale=locale, app_info_localization_id="ai-"+locale, version_localization_id="vi-"+locale,
        name=value, description="Description", keywords="keywords", support_url="https://example.com/support",
        privacy_policy_url="https://example.com/privacy") for locale, value in state.items()}
    client.update_app_info_localization.side_effect = lambda ident, **data: state.update({ident[3:]: data["name"]})
    context.set_asc_client(client)
    original = snapshots.publish_metadata_snapshot
    calls = []
    def fail_second(**kwargs):
        calls.append(kwargs["snapshot_id"])
        if len(calls) == 2:
            raise asc_state_error("unknown outcome", code="PUBLISH_OUTCOME_UNKNOWN", detail={"pending_id": "pending-second"})
        return original(**kwargs)
    monkeypatch.setattr(snapshots, "publish_metadata_snapshot", fail_second)
    result = snapshots.publish_with_audit(session_key=key, app_id="com.example.app", platform="IOS",
        locale_ids=list(state), fields=["name"], confirm_retention=True)
    assert result["partial_outcome"] and not result["published"]
    assert result["audits"][0]["receipt_id"] and result["audits"][0]["verified"]
    assert result["audits"][1]["pending_id"] == "pending-second" and result["audits"][1]["outcome_unknown"]
    assert result["unattempted_locales"] == ["de-DE"] and set(result["retained_baselines"]) == set(state)
    assert state == {"en-US": "New en-US", "fr-FR": "Old FR", "de-DE": "Old DE"}
    assert len(calls) == 2


async def test_prepare_as_first_call_explains_no_session_created(monkeypatch):
    from fastmcp import Client, FastMCP
    from asogenic.core_catalog import register_aso_catalog
    from asogenic.tools import aso, readiness

    key = session_key(bundle_id="com.example.app", platform="IOS", version_id="v1")
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="info", version_id="v1", is_editable=True,
        version_state="PREPARE_FOR_SUBMISSION", primary_locale="en-US")
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData(locale="en-US",
        app_info_localization_id="ai", version_localization_id="vi", name="Source")}
    context.set_asc_client(client)
    async def optimize(**kwargs):
        return {"name": "Suggested", "subtitle": "", "keywords": "new"}
    monkeypatch.setattr(aso, "optimize_source_search", optimize)
    monkeypatch.setattr(readiness, "get_release_readiness", lambda **kwargs: {"ready": False})
    server = FastMCP("prepare-test")
    register_aso_catalog(server)
    async with Client(server) as mcp:
        result = await mcp.call_tool("asogenic_prepare_app_store_metadata", {
            "app_id": "com.example.app", "platform": "IOS", "locale": "en-US", "seeds": ["example"]})
    assert result.data["source"]["session_stored"] is False
    assert "asogenic_fetch_source" in result.data["source"]["next_action"]
    assert context.SESSION_STORE.get(key) is None

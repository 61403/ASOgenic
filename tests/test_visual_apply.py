import copy
from threading import Lock

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import visual_apply


def row(placement_id, asset_id, kind="APP_SCREENSHOT"):
    return {"placement_id": placement_id, "placement_type": kind,
            "asset_kind": "image" if kind == "APP_SCREENSHOT" else "video", "asset_id": asset_id}


class Store:
    def __init__(self, data):
        self.data = copy.deepcopy(data)
        self.lock = Lock()
    def load(self, plan_id):
        with self.lock:
            return copy.deepcopy(self.data) if plan_id == "plan" else None
    def compare_and_swap(self, plan_id, revision, updated):
        with self.lock:
            if plan_id != "plan" or self.data["revision"] != revision:
                return False
            self.data = copy.deepcopy(updated)
            return True


def setup(monkeypatch, *, limit=3, before=None, desired=None):
    before = copy.deepcopy(before if before is not None else [row("video", "v1", "APP_PREVIEW"), row("old-p", "old"), row("keep-p", "keep")])
    target = {"localization_type": "appStoreVersionLocalizations", "localization_id": "loc", "locale": "en-US",
              "placement_group": "PHONE", "asset_ids": desired if desired is not None else ["new", "keep"]}
    group = {"target": target, "limit": limit, "before": copy.deepcopy(before)}
    plan = {"kind": "visual_batch_plan", "schema_version": 1, "revision": 0, "progress": None,
            "app_id": "com.example", "platform": "IOS", "resolved_app_id": "app", "version_id": "ver",
            "library_id": "lib", "groups": [group]}
    store = Store(plan)
    monkeypatch.setattr(context, "get_snapshot_store", lambda: store)
    live = copy.deepcopy(before)
    def build(**kwargs):
        result = copy.deepcopy(plan)
        result["groups"][0]["before"] = copy.deepcopy(live)
        return result
    monkeypatch.setattr(visual_apply, "_build_visual_plan", build)
    calls = []
    def create(**kwargs):
        calls.append(("create", kwargs["asset_id"]))
        live.append(row("created-" + kwargs["asset_id"], kwargs["asset_id"]))
    def delete(**kwargs):
        calls.append(("delete", kwargs["placement_id"]))
        live[:] = [item for item in live if item["placement_id"] != kwargs["placement_id"]]
    def reorder(**kwargs):
        calls.append(("order", kwargs["placement_ids"]))
        lookup = {item["placement_id"]: item for item in live}
        live[:] = [lookup[identifier] for identifier in kwargs["placement_ids"]]
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", create)
    monkeypatch.setattr(visual_apply.product_pages, "delete_placement", delete)
    monkeypatch.setattr(visual_apply.product_pages, "reorder_placements", reorder)
    return store, live, calls


def advance():
    return visual_apply.advance_visual_batch(plan_id="plan", confirm=True)


def test_batch_applies_incrementally_verifies_and_preserves_previews(monkeypatch):
    store, live, calls = setup(monkeypatch)
    assert advance()["status"] == "advanced"  # create with spare capacity
    assert calls == [("create", "new")]
    assert advance()["status"] == "advanced"  # remove old
    assert advance()["status"] == "advanced"  # order screenshots
    assert advance()["status"] == "complete"
    assert calls == [("create", "new"), ("delete", "old-p"), ("order", ["video", "created-new", "keep-p"])]
    assert [item["placement_id"] for item in live] == ["video", "created-new", "keep-p"]
    assert store.data["progress"]["complete"]
    assert advance()["status"] == "complete"


def test_batch_removes_first_only_when_group_is_full(monkeypatch):
    _, _, calls = setup(monkeypatch, limit=2)
    assert advance()["status"] == "advanced"
    assert calls == [("delete", "old-p")]
    assert advance()["status"] == "advanced"
    assert calls[1] == ("create", "new")


def test_ambiguous_create_is_never_retried_and_reconciles_when_visible(monkeypatch):
    store, live, calls = setup(monkeypatch)
    def timeout(**kwargs):
        calls.append(("create", kwargs["asset_id"]))
        raise TimeoutError("unknown outcome")
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", timeout)
    result = advance()
    assert result["status"] == "pending_unverified"
    assert store.data["progress"]["pending"]["operation"] == "create"
    assert advance()["status"] == "pending_unverified"
    assert calls == [("create", "new")]
    live.append(row("eventual-id", "new"))
    assert advance()["status"] == "advanced"
    assert store.data["progress"]["pending"] is None
    assert calls == [("create", "new")]


def test_batch_rejects_concurrent_changes_before_or_during_pending(monkeypatch):
    _, live, calls = setup(monkeypatch)
    live.append(row("unexpected", "other"))
    with pytest.raises(ASOgenicError) as exc:
        advance()
    assert exc.value.code == "BATCH_CONFLICT" and not calls
    _, live, calls = setup(monkeypatch)
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", lambda **kwargs: (_ for _ in ()).throw(TimeoutError()))
    assert advance()["status"] == "pending_unverified"
    live.append(row("unexpected", "other"))
    with pytest.raises(ASOgenicError) as exc:
        advance()
    assert exc.value.code == "BATCH_CONFLICT" and not calls


def test_batch_confirmation_and_snapshot_cas_failure_never_mutate_apple(monkeypatch):
    store, _, calls = setup(monkeypatch)
    with pytest.raises(ASOgenicError, match="confirmation"):
        visual_apply.advance_visual_batch(plan_id="plan", confirm=False)
    monkeypatch.setattr(store, "compare_and_swap", lambda *args: False)
    with pytest.raises(ASOgenicError) as exc:
        advance()
    assert exc.value.code == "BATCH_CONFLICT" and not calls


def test_completed_plan_detects_later_external_changes(monkeypatch):
    _, live, _ = setup(monkeypatch, before=[row("keep-p", "keep")], desired=["keep"])
    assert advance()["status"] == "complete"
    live.append(row("extra", "other"))
    with pytest.raises(ASOgenicError) as exc:
        advance()
    assert exc.value.code == "BATCH_CONFLICT"


def test_real_plan_and_local_journal_resume_across_store_instances(monkeypatch, tmp_path):
    from asogenic.services.local_snapshots import LocalSnapshotStore
    from asogenic.tools.visual_batch import prepare_visual_batch
    from tests.test_visual_batch import placement, target
    from tests.test_visual_batch import setup as plan_setup

    client, _, _, _, before = plan_setup(monkeypatch)
    monkeypatch.setattr(context, "get_snapshot_store", lambda: LocalSnapshotStore(tmp_path))
    def create(resource, *, attributes=None, relationships=None, **kwargs):
        if resource == "appAssetLibraryPlacements":
            asset = relationships["image"]["data"]["id"]
            before.append(placement("created-" + asset, "APP_SCREENSHOT", asset))
            return {"data": {"type": resource, "id": "created-" + asset}}
        assert resource == "appAssetLibraryPlacementOrderingRequests"
        ids = [record["id"] for record in relationships["orderedPlacements"]["data"]]
        lookup = {item["id"]: item for item in before}
        before[:] = [lookup[identifier] for identifier in ids]
        return {"data": {"type": resource, "id": "ordering-1"}}
    def delete(resource, resource_id, **kwargs):
        assert resource == "appAssetLibraryPlacements"
        before[:] = [item for item in before if item["id"] != resource_id]
    client.create_resource.side_effect = create
    client.delete_resource.side_effect = delete
    plan_id = prepare_visual_batch(app_id="com.example", platform="IOS", targets=[target()], confirm=True)["plan_id"]
    for _ in range(10):
        result = visual_apply.advance_visual_batch(plan_id=plan_id, confirm=True)
        if result["status"] == "complete":
            break
        assert result["status"] == "advanced"
    assert result["status"] == "complete"
    assert [item["id"] for item in before] == ["preview", "keep-placement", "created-new"]
    assert LocalSnapshotStore(tmp_path).load(plan_id)["progress"]["complete"]


def test_concurrent_workers_do_not_duplicate_in_flight_apple_write(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    _, live, calls = setup(monkeypatch)
    entered, release = Event(), Event()
    def slow_create(**kwargs):
        calls.append(("create", kwargs["asset_id"]))
        entered.set()
        assert release.wait(5)
        live.append(row("created-new", "new"))
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", slow_create)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(advance)
        assert entered.wait(5)
        assert advance()["status"] == "pending_unverified"
        release.set()
        assert worker.result(timeout=5)["status"] == "advanced"
    assert calls == [("create", "new")]


def test_pending_delete_reconciles_without_duplicate_request(monkeypatch):
    _, live, calls = setup(monkeypatch, limit=2)
    def delete_then_timeout(**kwargs):
        calls.append(("delete", kwargs["placement_id"]))
        live[:] = [item for item in live if item["placement_id"] != kwargs["placement_id"]]
        raise TimeoutError()
    monkeypatch.setattr(visual_apply.product_pages, "delete_placement", delete_then_timeout)
    assert advance()["status"] == "pending_unverified"
    assert advance()["status"] == "advanced"
    assert calls == [("delete", "old-p")]


def test_pending_order_reconciles_exact_group_order_without_repeating(monkeypatch):
    _, live, calls = setup(monkeypatch, before=[row("video", "v", "APP_PREVIEW"), row("p1", "one"), row("p2", "two")],
                           desired=["two", "one"])
    def order_then_timeout(**kwargs):
        calls.append(("order", kwargs["placement_ids"]))
        lookup = {entry["placement_id"]: entry for entry in live}
        live[:] = [lookup[identifier] for identifier in kwargs["placement_ids"]]
        raise TimeoutError()
    monkeypatch.setattr(visual_apply.product_pages, "reorder_placements", order_then_timeout)
    assert advance()["status"] == "pending_unverified"
    assert advance()["status"] == "advanced"
    assert advance()["status"] == "complete"
    assert calls == [("order", ["video", "p2", "p1"])]


def test_explicit_pending_recovery_requires_wait_and_risk_acknowledgement(monkeypatch):
    store, _, calls = setup(monkeypatch)
    now = [1000]
    monkeypatch.setattr(visual_apply.time, "time", lambda: now[0])
    def timeout(**kwargs):
        calls.append(("create", kwargs["asset_id"]))
        raise TimeoutError()
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", timeout)
    assert advance()["status"] == "pending_unverified"
    with pytest.raises(ASOgenicError) as exc:
        visual_apply.resolve_visual_batch_pending(plan_id="plan", confirm=True, acknowledge_late_write=True)
    assert exc.value.code == "BATCH_PENDING_RECENT" and exc.value.detail["retry_after_seconds"] == 120
    now[0] += 120
    with pytest.raises(ASOgenicError, match="acknowledge"):
        visual_apply.resolve_visual_batch_pending(plan_id="plan", confirm=True, acknowledge_late_write=False)
    assert len(calls) == 1
    result = visual_apply.resolve_visual_batch_pending(plan_id="plan", confirm=True, acknowledge_late_write=True)
    assert result["status"] == "retry_authorized"
    assert store.data["progress"]["pending"] is None
    assert store.data["progress"]["events"][-1]["result"] == "retry_authorized_after_unknown_outcome"
    assert len(calls) == 1  # recovery itself never repeats the Apple request
    assert advance()["status"] == "pending_unverified"
    assert len(calls) == 2


def test_pending_recovery_verifies_visible_result_without_wait_or_risk_acknowledgement(monkeypatch):
    store, live, calls = setup(monkeypatch)
    def timeout(**kwargs):
        calls.append(("create", kwargs["asset_id"]))
        raise TimeoutError()
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", timeout)
    assert advance()["status"] == "pending_unverified"
    live.append(row("visible", "new"))
    result = visual_apply.resolve_visual_batch_pending(plan_id="plan", confirm=True, acknowledge_late_write=False)
    assert result["status"] == "verified" and store.data["progress"]["pending"] is None
    assert len(calls) == 1


def test_pending_recovery_refuses_external_changes_and_missing_timestamp(monkeypatch):
    store, live, _ = setup(monkeypatch)
    monkeypatch.setattr(visual_apply.product_pages, "create_placement", lambda **kwargs: (_ for _ in ()).throw(TimeoutError()))
    assert advance()["status"] == "pending_unverified"
    live.append(row("foreign", "foreign"))
    with pytest.raises(ASOgenicError) as exc:
        visual_apply.resolve_visual_batch_pending(plan_id="plan", confirm=True, acknowledge_late_write=True)
    assert exc.value.code == "BATCH_CONFLICT"
    live.pop()
    del store.data["progress"]["pending"]["started_at_unix"]
    with pytest.raises(ASOgenicError) as exc:
        visual_apply.resolve_visual_batch_pending(plan_id="plan", confirm=True, acknowledge_late_write=True)
    assert exc.value.code == "BATCH_PENDING_UNVERIFIED"


def test_released_claim_is_not_sent_by_a_delayed_worker(monkeypatch):
    store, _, calls = setup(monkeypatch)
    original = visual_apply._build_visual_plan
    reads = [0]
    def build(**kwargs):
        result = original(**kwargs)
        reads[0] += 1
        if reads[0] == 2:
            with store.lock:
                store.data["revision"] += 1
                store.data["progress"]["pending"] = None
        return result
    monkeypatch.setattr(visual_apply, "_build_visual_plan", build)
    result = advance()
    assert result["status"] == "superseded"
    assert not calls

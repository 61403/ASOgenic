import base64
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools.visual_upload_batch import prepare_visual_upload_batch
from tests.test_visual_plan import reference


@pytest.fixture(autouse=True)
def reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def encoded(color="red"):
    output = io.BytesIO()
    Image.new("RGB", (10, 20), color).save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode()


def setup(monkeypatch):
    client = Mock()
    client.resolve_app.return_value = SimpleNamespace(app_id="app-1", version_id="version-1")
    client.get_resource.side_effect = lambda path: ({"data": {"type": "appAssetLibraries", "id": "library-1"}}
        if path.endswith("/assetLibrary") else reference())
    context.set_asc_client(client)
    store = Mock()
    store.create.return_value = "upload-plan"
    monkeypatch.setattr(context, "get_snapshot_store", lambda: store)
    return client, store


def entry(**changes):
    return {"id": "home", "file_name": "home.png", "placement_group": "PHONE", "image_base64": encoded(), **changes}


def prepare(**changes):
    args = {"app_id": "com.example.app", "platform": "IOS", "images": [entry()], "confirm": True}
    return prepare_visual_upload_batch(**{**args, **changes})


def test_prepare_upload_plan_hashes_sources_without_saving_bytes_or_writes(monkeypatch):
    client, store = setup(monkeypatch)
    result = prepare(images=[entry(), entry(id="settings", file_name="settings.png", image_base64=encoded("blue"))])
    assert result["plan_id"] == "upload-plan" and result["apple_writes"] is False
    assert result["human_review_required"] is True
    assert [row["id"] for row in result["plan"]["images"]] == ["home", "settings"]
    assert len(result["plan"]["images"][0]["image"]["sha256"]) == 64
    assert result["plan"]["images"][0]["matching_spec_ids"] == ["spec-one"]
    assert "image_base64" not in str(store.create.call_args) and encoded() not in str(result)
    client.create_resource.assert_not_called()


def test_prepare_upload_rejects_bad_source_wrong_spec_and_duplicate_ids(monkeypatch):
    client, store = setup(monkeypatch)
    with pytest.raises(ASOgenicError, match="confirmation"):
        prepare(confirm=False)
    client.resolve_app.assert_not_called()
    with pytest.raises(ASOgenicError, match="unique"):
        prepare(images=[entry(), entry()])
    with pytest.raises(ASOgenicError, match="invalid"):
        prepare(images=[entry(image_base64=base64.b64encode(b"not image").decode())])
    with pytest.raises(ASOgenicError, match="specification"):
        prepare(images=[entry(placement_group="UNKNOWN")])
    store.create.assert_not_called()


def test_upload_plan_does_not_persist_local_paths(monkeypatch, tmp_path):
    _, store = setup(monkeypatch)
    path = tmp_path / "private-file.png"
    path.write_bytes(base64.b64decode(encoded()))
    result = prepare(images=[entry(image_base64=None, image_path=str(path))])
    assert str(path) not in str(result)
    assert str(path) not in str(store.create.call_args)
    assert result["plan"]["images"][0]["image"]["sha256"]


def _runtime_upload_fixture(monkeypatch, tmp_path):
    from asogenic.services.local_snapshots import LocalSnapshotStore
    from asogenic.tools import media_io

    client, _ = setup(monkeypatch)
    monkeypatch.setattr(context, "get_snapshot_store", lambda: LocalSnapshotStore(tmp_path))
    state = {"reserved": False, "status": "AWAITING_UPLOAD", "uploaded_bytes": b"", "writes": []}
    content = base64.b64decode(encoded())
    def resource(path):
        if path.endswith("/assetLibrary"):
            return {"data": {"type": "appAssetLibraries", "id": "library-1"}}
        if path == "/v1/appAssetLibraryRefData":
            return reference()
        assert path == "/v1/appAssetLibraryImages/asset-1"
        return {"data": {"type": "appAssetLibraryImages", "id": "asset-1", "attributes": {
            "fileName": "home.png", "fileSize": len(content), "category": "APP_SCREENSHOTS_AND_PREVIEWS",
            "state": state["status"], "specId": "spec-one", "imageAsset": {"width": 10, "height": 20},
            "uploadOperations": [{"offset": 0, "length": len(content), "method": "PUT",
                                  "url": "https://store.blobstore.apple.com/file?secret=hidden"}]}}}
    client.get_resource.side_effect = resource
    client.list_resource.side_effect = lambda path, params: ([{"type": "appAssetLibraryImages", "id": "asset-1"}]
                                                              if state["reserved"] else [])
    def create(resource_type, **kwargs):
        assert resource_type == "appAssetLibraryImages"
        assert kwargs["attributes"]["fileSize"] == len(content)
        state["writes"].append("reserve")
        state["reserved"] = True
        return {"data": {"type": resource_type, "id": "asset-1"}}
    def commit(resource_type, asset_id, **kwargs):
        assert resource_type == "appAssetLibraryImages" and asset_id == "asset-1"
        assert kwargs["attributes"] == {"uploaded": True}
        state["writes"].append("commit")
        state["status"] = "UPLOAD_COMPLETE"
    client.create_resource.side_effect = create
    client.update_resource.side_effect = commit
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return None
    def send(request, timeout):
        body = b""
        while chunk := request.data.read(16):
            body += chunk
        state["writes"].append("upload")
        state["uploaded_bytes"] = body
        return Response()
    monkeypatch.setattr(media_io, "_open_upload", send)
    return client, state, content


def test_upload_batch_resumes_each_stage_without_storing_source_or_signed_urls(monkeypatch, tmp_path):
    from asogenic.services.local_snapshots import LocalSnapshotStore
    from asogenic.tools.visual_upload_batch import advance_visual_upload_batch

    _, state, content = _runtime_upload_fixture(monkeypatch, tmp_path)
    plan_id = prepare()["plan_id"]
    run = lambda **kwargs: advance_visual_upload_batch(plan_id=plan_id, confirm=True, **kwargs)
    assert run(image_base64=encoded())["status"] == "reserved"
    with pytest.raises(ASOgenicError, match="approved SHA-256"):
        run(image_base64=encoded("blue"))
    assert state["writes"] == ["reserve"]
    assert run(image_base64=encoded())["status"] == "uploaded"
    assert state["uploaded_bytes"] == content
    assert run()["status"] == "processing"
    assert run()["status"] == "processing"
    state["status"] = "PREPARE_FOR_SUBMISSION"
    result = run()
    assert result["status"] == "complete"
    assert result["progress"]["results"][0]["asset_id"] == "asset-1"
    assert result["progress"]["results"][0]["apple_original_hash_verified"] is False
    assert [event["result"] for event in result["progress"]["events"]] == [
        "started", "created", "started", "submitted", "started", "submitted", "verified"]
    assert state["writes"] == ["reserve", "upload", "commit"]
    saved = LocalSnapshotStore(tmp_path).load(plan_id)
    assert "secret=hidden" not in str(saved) and encoded() not in str(saved)
    assert run()["status"] == "complete"


def test_upload_batch_unknown_reservation_and_commit_never_retry_automatically(monkeypatch, tmp_path):
    from asogenic.tools.visual_upload_batch import advance_visual_upload_batch

    client, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    plan_id = prepare()["plan_id"]
    client.create_resource.side_effect = TimeoutError("reservation unknown")
    run = lambda **kwargs: advance_visual_upload_batch(plan_id=plan_id, confirm=True, **kwargs)
    assert run(image_base64=encoded())["status"] == "pending_unverified"
    assert run(image_base64=encoded())["status"] == "pending_unverified"
    assert client.create_resource.call_count == 1
    # A separate plan can reconcile a timed-out commit by observing Apple's processed state.
    client, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    other_id = prepare()["plan_id"]
    run_other = lambda **kwargs: advance_visual_upload_batch(plan_id=other_id, confirm=True, **kwargs)
    assert run_other(image_base64=encoded())["status"] == "reserved"
    assert run_other(image_base64=encoded())["status"] == "uploaded"
    def commit_then_timeout(*args, **kwargs):
        state["status"] = "UPLOAD_COMPLETE"
        raise TimeoutError("commit unknown")
    client.update_resource.side_effect = commit_then_timeout
    assert run_other()["status"] == "pending_unverified"
    assert run_other()["status"] == "processing"
    state["status"] = "PREPARE_FOR_SUBMISSION"
    assert run_other()["status"] == "complete"
    assert client.update_resource.call_count == 1


def test_upload_batch_unknown_transfer_is_not_committed_or_retried(monkeypatch, tmp_path):
    from asogenic.tools import media_io
    from asogenic.tools.visual_upload_batch import advance_visual_upload_batch

    client, _, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    plan_id = prepare()["plan_id"]
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "reserved"
    def fail(request, timeout):
        raise OSError(request.full_url)
    monkeypatch.setattr(media_io, "_open_upload", fail)
    result = advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())
    assert result["status"] == "pending_unverified" and "secret=hidden" not in str(result)
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True)["status"] == "pending_unverified"
    client.update_resource.assert_not_called()


def test_upload_recovery_attaches_confirmed_reservation_without_automatic_write(monkeypatch, tmp_path):
    import time

    from asogenic.tools.visual_upload_batch import (
        advance_visual_upload_batch,
        resolve_visual_upload_pending,
    )

    client, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    now = [1000]
    monkeypatch.setattr(time, "time", lambda: now[0])
    plan_id = prepare()["plan_id"]
    def reserve_then_timeout(*args, **kwargs):
        state["reserved"] = True
        state["writes"].append("reserve")
        raise TimeoutError()
    client.create_resource.side_effect = reserve_then_timeout
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "pending_unverified"
    with pytest.raises(ASOgenicError) as exc:
        resolve_visual_upload_pending(plan_id=plan_id, action="attach_reservation", asset_id="asset-1", confirm=True, acknowledge_late_write=True)
    assert exc.value.code == "BATCH_PENDING_RECENT"
    now[0] += 300
    with pytest.raises(ASOgenicError, match="acknowledge"):
        resolve_visual_upload_pending(plan_id=plan_id, action="attach_reservation", asset_id="asset-1", confirm=True, acknowledge_late_write=False)
    result = resolve_visual_upload_pending(plan_id=plan_id, action="attach_reservation", asset_id="asset-1", confirm=True, acknowledge_late_write=True)
    assert result["status"] == "recovery_recorded" and result["progress"]["pending"]["phase"] == "reserved"
    assert state["writes"] == ["reserve"]
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "uploaded"


def test_upload_recovery_retries_same_reservation_only_after_explicit_ack(monkeypatch, tmp_path):
    import time

    from asogenic.tools import media_io
    from asogenic.tools.visual_upload_batch import (
        advance_visual_upload_batch,
        resolve_visual_upload_pending,
    )

    _, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    now = [1000]
    monkeypatch.setattr(time, "time", lambda: now[0])
    plan_id = prepare()["plan_id"]
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "reserved"
    original_send = media_io._open_upload
    monkeypatch.setattr(media_io, "_open_upload", lambda request, timeout: (_ for _ in ()).throw(TimeoutError()))
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "pending_unverified"
    now[0] += 300
    result = resolve_visual_upload_pending(plan_id=plan_id, action="retry", confirm=True, acknowledge_late_write=True)
    assert result["progress"]["pending"]["phase"] == "reserved" and state["writes"] == ["reserve"]
    monkeypatch.setattr(media_io, "_open_upload", original_send)
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "uploaded"
    assert state["writes"] == ["reserve", "upload"]


def test_concurrent_upload_workers_do_not_repeat_transfer(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from asogenic.tools import media_io
    from asogenic.tools.visual_upload_batch import advance_visual_upload_batch

    _, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    plan_id = prepare()["plan_id"]
    assert advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())["status"] == "reserved"
    entered, release = Event(), Event()
    original = media_io._open_upload
    def slow(request, timeout):
        entered.set()
        assert release.wait(5)
        return original(request, timeout)
    monkeypatch.setattr(media_io, "_open_upload", slow)
    def transfer():
        return advance_visual_upload_batch(plan_id=plan_id, confirm=True, image_base64=encoded())
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(transfer)
        assert entered.wait(5)
        assert advance_visual_upload_batch(plan_id=plan_id, confirm=True)["status"] == "pending_unverified"
        release.set()
        assert worker.result(timeout=5)["status"] == "uploaded"
    assert state["writes"] == ["reserve", "upload"]


def test_upload_batch_rechecks_specs_before_commit(monkeypatch, tmp_path):
    from asogenic.tools.visual_upload_batch import advance_visual_upload_batch

    client, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    plan_id = prepare()["plan_id"]
    run = lambda **kwargs: advance_visual_upload_batch(plan_id=plan_id, confirm=True, **kwargs)
    assert run(image_base64=encoded())["status"] == "reserved"
    assert run(image_base64=encoded())["status"] == "uploaded"
    original = client.get_resource.side_effect
    def changed(path):
        if path == "/v1/appAssetLibraryRefData":
            return {"data": []}
        return original(path)
    client.get_resource.side_effect = changed
    with pytest.raises(ASOgenicError) as exc:
        run()
    assert exc.value.code == "BATCH_CONFLICT"
    assert state["writes"] == ["reserve", "upload"]
    client.update_resource.assert_not_called()


def test_upload_batch_processes_multiple_images_in_order(monkeypatch, tmp_path):
    from asogenic.tools.visual_upload_batch import advance_visual_upload_batch

    client, state, _ = _runtime_upload_fixture(monkeypatch, tmp_path)
    asset_ids = []
    original_get = client.get_resource.side_effect
    def get(path):
        if path == "/v1/appAssetLibraryImages/asset-2":
            response = original_get("/v1/appAssetLibraryImages/asset-1")
            response["data"]["id"] = "asset-2"
            return response
        return original_get(path)
    client.get_resource.side_effect = get
    def listing(path, params):
        return [{"type": "appAssetLibraryImages", "id": asset} for asset in asset_ids]
    client.list_resource.side_effect = listing
    def reserve(resource, **kwargs):
        asset_id = f"asset-{len(asset_ids) + 1}"
        asset_ids.append(asset_id)
        state["status"] = "AWAITING_UPLOAD"
        state["writes"].append("reserve")
        return {"data": {"type": "appAssetLibraryImages", "id": asset_id}}
    def commit(resource, asset_id, **kwargs):
        state["writes"].append("commit")
        state["status"] = "UPLOAD_COMPLETE"
    client.create_resource.side_effect = reserve
    client.update_resource.side_effect = commit
    plan_id = prepare(images=[entry(), entry(id="second")])["plan_id"]
    run = lambda **kwargs: advance_visual_upload_batch(plan_id=plan_id, confirm=True, **kwargs)
    for index in range(2):
        assert run(image_base64=encoded())["status"] == "reserved"
        assert run(image_base64=encoded())["status"] == "uploaded"
        assert run()["status"] == "processing"
        state["status"] = "PREPARE_FOR_SUBMISSION"
        result = run()
        assert result["status"] == ("advanced" if index == 0 else "complete")
    assert [item["asset_id"] for item in result["progress"]["results"]] == ["asset-1", "asset-2"]
    assert state["writes"] == ["reserve", "upload", "commit", "reserve", "upload", "commit"]

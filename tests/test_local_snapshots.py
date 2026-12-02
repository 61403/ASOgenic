import json
import os

import pytest

from asogenic.services.local_snapshots import LocalSnapshotStore


def test_local_snapshot_persists_privately_and_deletes(tmp_path):
    store = LocalSnapshotStore(tmp_path)
    assert store.list() == []
    assert not (tmp_path / "metadata-snapshots").exists()
    snapshot_id = store.create({"name": "private"}, retention_days=30)
    path = tmp_path / "metadata-snapshots" / f"{snapshot_id}.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o077 == 0
    assert LocalSnapshotStore(tmp_path).load(snapshot_id) == {"name": "private"}
    assert store.list()[0]["id"] == snapshot_id
    assert store.delete(snapshot_id)
    assert not store.delete(snapshot_id)


def test_local_snapshot_expiry_and_path_validation(tmp_path):
    store = LocalSnapshotStore(tmp_path)
    snapshot_id = store.create({"name": "private"}, retention_days=1)
    path = tmp_path / "metadata-snapshots" / f"{snapshot_id}.json"
    record = json.loads(path.read_text())
    record["expires_at"] = "2000-01-01T00:00:00+00:00"
    path.write_text(json.dumps(record))
    assert store.load(snapshot_id) is None
    assert store.list() == []
    assert store.purge_expired() == 1
    with pytest.raises(ValueError):
        store.load("../../escape")
    with pytest.raises(ValueError):
        store.create({}, retention_days=0)


def test_local_snapshot_rejects_public_directory_and_symlink(tmp_path):
    store = LocalSnapshotStore(tmp_path)
    directory = tmp_path / "metadata-snapshots"
    directory.mkdir(mode=0o755)
    os.chmod(directory, 0o755)
    with pytest.raises(PermissionError):
        store.create({}, retention_days=1)
    os.chmod(directory, 0o700)
    snapshot_id = "snap_" + "a" * 32
    (directory / f"{snapshot_id}.json").symlink_to(tmp_path / "target")
    with pytest.raises(OSError):
        store.load(snapshot_id)


def test_snapshot_compare_and_swap_is_atomic_and_preserves_private_retention(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    first = LocalSnapshotStore(tmp_path)
    second = LocalSnapshotStore(tmp_path)
    snapshot_id = first.create({"revision": 0, "value": "original"}, retention_days=3)
    barrier = Barrier(2)
    def update(store, value):
        barrier.wait()
        return store.compare_and_swap(snapshot_id, 0, {"revision": 1, "value": value})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda args: update(*args), [(first, "first"), (second, "second")]))
    assert sorted(results) == [False, True]
    result = first.load(snapshot_id)
    assert result["revision"] == 1 and result["value"] in {"first", "second"}
    assert (tmp_path / "metadata-snapshots" / f"{snapshot_id}.json").stat().st_mode & 0o777 == 0o600
    assert len(first.list()) == 1
    with pytest.raises(ValueError, match="revision"):
        first.compare_and_swap(snapshot_id, 1, {"revision": 3})
    assert first.delete(snapshot_id)
    assert not first.compare_and_swap(snapshot_id, 1, {"revision": 2})


def test_snapshot_compare_and_swap_refuses_expired_or_symlinked_lock(tmp_path):
    store = LocalSnapshotStore(tmp_path)
    snapshot_id = store.create({"revision": 0}, retention_days=1)
    directory = tmp_path / "metadata-snapshots"
    (directory / f".{snapshot_id}.lock").symlink_to(tmp_path / "outside")
    with pytest.raises(OSError):
        store.compare_and_swap(snapshot_id, 0, {"revision": 1})
    (directory / f".{snapshot_id}.lock").unlink()
    path = directory / f"{snapshot_id}.json"
    record = json.loads(path.read_text())
    record["expires_at"] = "2000-01-01T00:00:00+00:00"
    path.write_text(json.dumps(record))
    assert not store.compare_and_swap(snapshot_id, 0, {"revision": 1})

"""Owner-local durable metadata snapshots for the stdio runtime.

No filesystem operations occur until explicitly requested. Files live under the configured
local state directory, have owner-only permissions, and use server-generated identifiers.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_ID = re.compile(r"snap_[0-9a-f]{32}\Z")


class LocalSnapshotStore:
    def __init__(self, state_dir: Path) -> None:
        self._directory = state_dir / "metadata-snapshots"

    def _path(self, snapshot_id: str) -> Path:
        if not _ID.fullmatch(snapshot_id):
            raise ValueError("invalid snapshot id")
        return self._directory / f"{snapshot_id}.json"

    def _check_directory(self) -> None:
        info = self._directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise PermissionError("snapshot directory must be private and owned by the current user")

    def create(self, data: dict[str, Any], *, retention_days: int) -> str:
        if not 1 <= retention_days <= 365:
            raise ValueError("retention_days must be between 1 and 365")
        now = datetime.now(UTC)
        snapshot_id = "snap_" + secrets.token_hex(16)
        encoded = json.dumps({"id": snapshot_id, "created_at": now.isoformat(),
                              "expires_at": (now + timedelta(days=retention_days)).isoformat(),
                              "data": data}, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_directory()
        temporary = self._directory / (".pending-" + secrets.token_hex(16))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            # Linking only after fsync makes an incomplete file invisible as a snapshot and
            # refuses to overwrite an existing identifier, even across concurrent processes.
            os.link(temporary, self._path(snapshot_id))
            directory_fd = os.open(self._directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)
        return snapshot_id

    def _read(self, snapshot_id: str) -> dict[str, Any] | None:
        try:
            self._check_directory()
            fd = os.open(self._path(snapshot_id), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                raise PermissionError("snapshot file must be private and owned by the current user")
            record: dict[str, Any] = json.load(file)
        if record.get("id") != snapshot_id:
            raise ValueError("snapshot identity mismatch")
        return record

    def load(self, snapshot_id: str) -> dict[str, Any] | None:
        record = self._read(snapshot_id)
        if record is None or datetime.fromisoformat(record["expires_at"]) <= datetime.now(UTC):
            return None
        data: dict[str, Any] = record["data"]
        return data

    @contextmanager
    def _mutation_lock(self, snapshot_id: str) -> Iterator[bool]:
        """Short, cross-process nonblocking lock; lock files persist to avoid inode replacement races."""
        import fcntl

        self._check_directory()
        self._path(snapshot_id)  # validate before constructing a lock path
        lock_path = self._directory / f".{snapshot_id}.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                raise PermissionError("snapshot lock must be a private file owned by the current user")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def compare_and_swap(self, snapshot_id: str, expected_revision: int, data: dict[str, Any]) -> bool:
        if (isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 0 or
            not isinstance(data.get("revision"), int) or isinstance(data.get("revision"), bool) or
            data["revision"] != expected_revision + 1):
            raise ValueError("snapshot revision must advance by exactly one")
        try:
            with self._mutation_lock(snapshot_id) as acquired:
                if not acquired:
                    return False
                record = self._read(snapshot_id)
                if record is None or datetime.fromisoformat(record["expires_at"]) <= datetime.now(UTC):
                    return False
                current = record.get("data")
                revision = current.get("revision") if isinstance(current, dict) else None
                if not isinstance(revision, int) or isinstance(revision, bool) or revision != expected_revision:
                    return False
                record["data"] = data
                encoded = json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")
                temporary = self._directory / (".pending-" + secrets.token_hex(16))
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    with os.fdopen(fd, "wb") as file:
                        file.write(encoded)
                        file.flush()
                        os.fsync(file.fileno())
                    os.replace(temporary, self._path(snapshot_id))
                    directory_fd = os.open(self._directory, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                finally:
                    temporary.unlink(missing_ok=True)
                return True
        except FileNotFoundError:
            return False

    def list(self) -> list[dict[str, str]]:
        if not self._directory.exists():
            return []
        results = []
        for path in self._directory.glob("snap_*.json"):
            snapshot_id = path.stem
            if not _ID.fullmatch(snapshot_id):
                continue
            record = self._read(snapshot_id)
            if record is not None and datetime.fromisoformat(record["expires_at"]) > datetime.now(UTC):
                results.append({key: record[key] for key in ("id", "created_at", "expires_at")})
        return sorted(results, key=lambda entry: (entry["created_at"], entry["id"]), reverse=True)

    def delete(self, snapshot_id: str) -> bool:
        try:
            with self._mutation_lock(snapshot_id) as acquired:
                if not acquired:
                    raise BlockingIOError("snapshot is being updated")
                self._path(snapshot_id).unlink()
                return True
        except FileNotFoundError:
            return False

    def purge_expired(self) -> int:
        if not self._directory.exists():
            return 0
        removed = 0
        for path in self._directory.glob("snap_*.json"):
            snapshot_id = path.stem
            if not _ID.fullmatch(snapshot_id):
                continue
            record = self._read(snapshot_id)
            if record is not None and datetime.fromisoformat(record["expires_at"]) <= datetime.now(UTC):
                removed += int(self.delete(snapshot_id))
        return removed

"""Binary media sources and Apple signed-upload plumbing.

The MCP surface keeps Base64 for backwards compatibility, but large App Store previews must be
provided as a local file (or by a future hosted staging session).  This module deliberately keeps
the source abstraction independent from any particular App Store resource so screenshots,
previews, and Asset Library media use the same checksum/chunking behavior.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import urllib.request
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, cast
from urllib.parse import urlsplit

from asogenic import context
from asogenic.errors import ASOgenicError, asc_state_error, validation_error

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def open_staged_media(upload_id: str) -> AbstractContextManager[tuple[BinarySource, str]]:
    """Resolve a staged source through an optional runtime adapter."""
    opener = getattr(context.get_runtime(), "open_staged_media", None)
    if not callable(opener):
        raise validation_error("staged uploads are unavailable in this runtime; provide a local path or Base64", field_name="staged_upload_id")
    return cast(AbstractContextManager[tuple[BinarySource, str]], opener(upload_id))


@dataclass(frozen=True)
class BinarySource:
    """A seekable source with a stable size and MD5 checksum."""

    _data: bytes | None
    _path: Path | None
    size: int
    checksum: str
    _stream: BinaryIO | None = None

    @classmethod
    def from_inputs(
        cls,
        *,
        base64_value: str | None = None,
        file_path: str | None = None,
        field_name: str = "asset",
    ) -> BinarySource:
        if bool(base64_value) == bool(file_path):
            raise validation_error(
                f"provide exactly one of {field_name}_base64 or {field_name}_path",
                field_name=field_name,
            )
        if file_path:
            if not context.get_runtime().allows_local_files:
                raise validation_error(
                    "local media paths are available only in stdio/local deployments; hosted callers must use staged_upload_id where supported, Base64 within the request limit, or the local stdio server",
                    field_name=f"{field_name}_path",
                )
            path = Path(file_path).expanduser()
            if not path.is_file():
                raise validation_error(f"file does not exist: {path}", field_name=f"{field_name}_path")
            if not os.access(path, os.R_OK):
                raise validation_error(f"file is not readable: {path}", field_name=f"{field_name}_path")
            digest = hashlib.md5()
            size = 0
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                    size += len(chunk)
            if size == 0:
                raise validation_error("media file is empty", field_name=f"{field_name}_path")
            return cls(_data=None, _path=path, size=size, checksum=digest.hexdigest())

        assert base64_value is not None
        try:
            data = base64.b64decode(base64_value, validate=True)
        except Exception as exc:
            raise validation_error(
                f"value is not valid base64: {exc}", field_name=f"{field_name}_base64"
            ) from exc
        if not data:
            raise validation_error("decoded media is empty", field_name=f"{field_name}_base64")
        return cls(_data=data, _path=None, size=len(data), checksum=hashlib.md5(data).hexdigest())

    def _open(self) -> BinaryIO:
        if self._path is None:
            raise AssertionError("in-memory source has no file handle")
        return self._path.open("rb")

    def read_range(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise ValueError("upload operation range is outside the source")
        if self._data is not None:
            return self._data[offset : offset + length]
        if self._stream is not None:
            self._stream.seek(offset)
            return self._stream.read(length)
        with self._open() as stream:
            stream.seek(offset)
            return stream.read(length)


def png_has_alpha(source: BinarySource) -> bool | None:
    """Return PNG alpha-channel presence when the source is a recognizable PNG."""
    header = source.read_range(0, min(source.size, 26))
    if len(header) < 26 or header[:8] != PNG_SIGNATURE or header[12:16] != b"IHDR":
        return None
    return header[25] in {4, 6}


class _RangeStream:
    """Read a bounded byte range without loading an entire Apple upload part into memory."""

    def __init__(self, source: BinarySource, offset: int, length: int) -> None:
        self._source = source
        self._position = offset
        self.remaining = length

    def read(self, size: int = -1) -> bytes:
        if self.remaining == 0:
            return b""
        length = min(self.remaining, 1024 * 1024, size if size >= 0 else 1024 * 1024)
        if length == 0:
            return b""
        chunk = self._source.read_range(self._position, length)
        if len(chunk) != length:
            raise OSError("media source ended before an upload part was complete")
        self._position += length
        self.remaining -= length
        return chunk


def _open_upload(request: urllib.request.Request, timeout: float) -> Any:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    return opener.open(request, timeout=timeout)


def _validate_upload_operations(source: BinarySource, operations: list[dict[str, Any]]) -> list[tuple[int, int, str, dict[str, str]]]:
    if not isinstance(operations, list) or not operations or len(operations) > 1000:
        raise asc_state_error("App Store Connect returned no usable upload operations", code="STATE_ERROR")
    prepared: list[tuple[int, int, str, dict[str, str]]] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise asc_state_error("App Store Connect returned a malformed media upload operation", code="STATE_ERROR")
        offset, length, url = operation.get("offset"), operation.get("length"), operation.get("url")
        method = operation.get("method", "PUT")
        if (isinstance(offset, bool) or not isinstance(offset, int) or isinstance(length, bool) or not isinstance(length, int)
            or offset < 0 or length <= 0 or offset + length > source.size or not isinstance(url, str)
            or len(url) > 8192 or method != "PUT"):
            raise asc_state_error("App Store Connect returned a malformed media upload operation", code="STATE_ERROR")
        try:
            parsed = urlsplit(url)
            host, port = parsed.hostname, parsed.port
        except ValueError:
            raise asc_state_error("App Store Connect returned an unsafe upload URL", code="UNSAFE_UPLOAD_URL") from None
        if (parsed.scheme != "https" or not host or not host.endswith((".apple.com", ".amazonaws.com"))
            or port not in (None, 443) or parsed.username or parsed.password or parsed.fragment
            or any(ord(char) < 32 or ord(char) == 127 for char in url)):
            raise asc_state_error("App Store Connect returned an unsafe upload URL", code="UNSAFE_UPLOAD_URL")
        raw_headers = operation.get("requestHeaders") or []
        if not isinstance(raw_headers, list) or len(raw_headers) > 100:
            raise asc_state_error("App Store Connect returned malformed upload headers", code="STATE_ERROR")
        headers: dict[str, str] = {}
        names: set[str] = set()
        for header in raw_headers:
            if not isinstance(header, dict) or not isinstance(header.get("name"), str) or not isinstance(header.get("value"), str):
                raise asc_state_error("App Store Connect returned malformed upload headers", code="STATE_ERROR")
            name, value = header["name"], header["value"]
            lower = name.lower()
            if (not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}", name) or lower in names or
                lower in {"host", "transfer-encoding", "proxy-authorization", "connection", "cookie"} or
                len(value) > 8192 or "\r" in value or "\n" in value):
                raise asc_state_error("App Store Connect returned unsafe upload headers", code="STATE_ERROR")
            if lower == "content-length" and value != str(length):
                raise asc_state_error("App Store Connect returned an invalid upload length", code="STATE_ERROR")
            names.add(lower)
            headers[name] = value
        if "content-length" not in names:
            headers["Content-Length"] = str(length)
        prepared.append((offset, length, url, headers))
    expected = 0
    for offset, length, _url, _headers in sorted(prepared, key=lambda item: item[0]):
        if offset != expected:
            raise asc_state_error("Apple upload parts do not cover the source exactly once", code="STATE_ERROR")
        expected += length
    if expected != source.size:
        raise asc_state_error("Apple upload parts do not cover the source exactly once", code="STATE_ERROR")
    return prepared


def upload_operations(source: BinarySource, operations: list[dict[str, Any]], *, timeout: float = 120.0) -> None:
    """Stream validated Apple-provided parts without proxies, redirects, or URL-bearing errors."""
    prepared = _validate_upload_operations(source, operations)
    for offset, length, url, headers in prepared:
        stream = _RangeStream(source, offset, length)
        request = urllib.request.Request(url, data=stream, headers=headers, method="PUT")
        try:
            with _open_upload(request, timeout) as response:
                if not isinstance(response.status, int) or not 200 <= response.status < 300:
                    raise asc_state_error("uploading media bytes failed", code="STATE_ERROR")
                if stream.remaining:
                    raise asc_state_error("media upload ended before all bytes were sent", code="STATE_ERROR")
        except ASOgenicError:
            raise
        except Exception:  # noqa: BLE001 - network exception text may contain signed URLs or headers
            raise asc_state_error("uploading media bytes failed; the upload outcome may be unknown", code="STATE_ERROR") from None

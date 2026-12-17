"""App-scoped App Store Connect analytics report discovery.

References: https://developer.apple.com/documentation/appstoreconnectapi/downloading-analytics-reports
The report request is persistent Apple state; list operations never create one.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from asogenic import context
from asogenic.errors import ASOgenicError, asc_state_error, validation_error

_ID = re.compile(r"[A-Za-z0-9_-]{1,255}\Z")
_ACCESS_TYPES = {"ONGOING", "ONE_TIME_SNAPSHOT"}
_CATEGORIES = {"APP_USAGE", "APP_STORE_ENGAGEMENT", "COMMERCE", "FRAMEWORK_USAGE", "PERFORMANCE"}
_GRANULARITIES = {"DAILY", "WEEKLY", "MONTHLY"}


def _validate_id(value: str, field: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise validation_error("invalid resource identifier", field_name=field)


def _list(client: Any, path: str, resource_type: str, *, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    records = client.list_resource(path, params=params or {})
    if not isinstance(records, list) or any(not isinstance(row, dict) or row.get("type") != resource_type or
                                            not isinstance(row.get("id"), str) or not _ID.fullmatch(row["id"])
                                            for row in records):
        raise asc_state_error("Apple returned malformed analytics resources", code="MALFORMED_RESPONSE")
    return records


def _app_id(client: Any, bundle_id: str) -> str:
    if not isinstance(bundle_id, str) or not bundle_id.strip() or len(bundle_id) > 255:
        raise validation_error("app_id must be a bundle identifier or numeric App Store ID", field_name="app_id")
    app_id: str = client.find_app_by_bundle_id(bundle_id).id
    _validate_id(app_id, "app_id")
    return app_id


def _requests(client: Any, app_id: str) -> list[dict[str, Any]]:
    try:
        return _list(client, f"/v1/apps/{_app_id(client, app_id)}/analyticsReportRequests", "analyticsReportRequests")
    except ASOgenicError as exc:
        if exc.detail.get("status_code") == 403 and "REQUIRED_AGREEMENTS" not in exc.code:
            exc.message += ". Check that the API key has access to this app and the Sales and Reports or Finance role required for analytics reports"
        raise


def _require_child(rows: list[dict[str, Any]], resource_id: str, field: str) -> dict[str, Any]:
    _validate_id(resource_id, field)
    found = next((row for row in rows if row["id"] == resource_id), None)
    if found is None:
        raise asc_state_error(f"{field} is not associated with the selected parent", code="NOT_FOUND")
    return found


def _reports(client: Any, app_id: str, request_id: str) -> list[dict[str, Any]]:
    _validate_id(request_id, "request_id")
    _require_child(_requests(client, app_id), request_id, "request_id")
    return _list(client, f"/v1/analyticsReportRequests/{request_id}/reports", "analyticsReports")


def _instances(client: Any, app_id: str, request_id: str, report_id: str) -> list[dict[str, Any]]:
    _validate_id(report_id, "report_id")
    _require_child(_reports(client, app_id, request_id), report_id, "report_id")
    return _list(client, f"/v1/analyticsReports/{report_id}/instances", "analyticsReportInstances")


def _segments(client: Any, app_id: str, request_id: str, report_id: str, instance_id: str) -> list[dict[str, Any]]:
    _validate_id(instance_id, "instance_id")
    _require_child(_instances(client, app_id, request_id, report_id), instance_id, "instance_id")
    return _list(client, f"/v1/analyticsReportInstances/{instance_id}/segments", "analyticsReportSegments")


def _attrs(row: dict[str, Any]) -> dict[str, Any]:
    attrs = row.get("attributes")
    return attrs if isinstance(attrs, dict) else {}


def list_requests(*, app_id: str) -> dict[str, Any]:
    rows = _requests(context.get_asc_client(), app_id)
    return {"app_id": app_id, "source": "app_store_connect", "requests": [
        {"id": row["id"], "access_type": _attrs(row).get("accessType"),
         "stopped_due_to_inactivity": _attrs(row).get("stoppedDueToInactivity")} for row in rows],
        "note": "Reports are asynchronous; new requests can take 1–2 days to generate data."}


def create_request(*, app_id: str, access_type: str, confirm: bool, reuse_existing: bool = True) -> dict[str, Any]:
    if not confirm:
        raise validation_error("explicit confirmation is required to request analytics reports", field_name="confirm")
    if access_type not in _ACCESS_TYPES:
        raise validation_error("access_type must be ONGOING or ONE_TIME_SNAPSHOT", field_name="access_type")
    client = context.get_asc_client()
    resolved_app_id = _app_id(client, app_id)
    existing = _list(client, f"/v1/apps/{resolved_app_id}/analyticsReportRequests", "analyticsReportRequests")
    existing_request = next((row for row in existing if _attrs(row).get("accessType") == access_type
                             and _attrs(row).get("stoppedDueToInactivity") is not True), None)
    if existing_request is not None and reuse_existing:
        status = "already_exists" if _attrs(existing_request).get("stoppedDueToInactivity") is False else "existing_status_unknown"
        return {"app_id": app_id, "request_id": existing_request["id"], "result": status, "access_type": access_type}
    response = client.create_resource("analyticsReportRequests", attributes={"accessType": access_type},
                                      relationships={"app": {"data": {"type": "apps", "id": resolved_app_id}}})
    data = response.get("data")
    if not isinstance(data, dict) or data.get("type") != "analyticsReportRequests" or not isinstance(data.get("id"), str):
        raise asc_state_error("Apple returned a malformed report request", code="MALFORMED_RESPONSE")
    _validate_id(data["id"], "request_id")
    return {"app_id": app_id, "request_id": data["id"], "result": "created", "access_type": access_type,
            "note": "Report generation is asynchronous and may take 1–2 days."}


def list_reports(*, app_id: str, request_id: str, category: str | None = None) -> dict[str, Any]:
    if category is not None and category not in _CATEGORIES:
        raise validation_error("unsupported analytics report category", field_name="category")
    rows = _reports(context.get_asc_client(), app_id, request_id)
    result = [{"id": row["id"], "name": _attrs(row).get("name"), "category": _attrs(row).get("category")}
              for row in rows if category is None or _attrs(row).get("category") == category]
    return {"app_id": app_id, "request_id": request_id, "source": "app_store_connect", "reports": result}


def list_instances(*, app_id: str, request_id: str, report_id: str, granularity: str | None = None,
                   processing_date: str | None = None) -> dict[str, Any]:
    if granularity is not None and granularity not in _GRANULARITIES:
        raise validation_error("unsupported granularity", field_name="granularity")
    if processing_date is not None:
        try:
            if date.fromisoformat(processing_date).isoformat() != processing_date:
                raise ValueError("invalid date")
        except (TypeError, ValueError) as exc:
            raise validation_error("processing_date must use YYYY-MM-DD", field_name="processing_date") from exc
    rows = _instances(context.get_asc_client(), app_id, request_id, report_id)
    instances = [{"id": row["id"], "granularity": _attrs(row).get("granularity"),
                  "processing_date": _attrs(row).get("processingDate")} for row in rows
                 if (granularity is None or _attrs(row).get("granularity") == granularity)
                 and (processing_date is None or _attrs(row).get("processingDate") == processing_date)]
    return {"app_id": app_id, "request_id": request_id, "report_id": report_id,
            "source": "app_store_connect", "instances": instances,
            "note": "Processing date is not necessarily the date of every record in the report."}


def list_segments(*, app_id: str, request_id: str, report_id: str, instance_id: str) -> dict[str, Any]:
    rows = _segments(context.get_asc_client(), app_id, request_id, report_id, instance_id)
    return {"app_id": app_id, "request_id": request_id, "report_id": report_id, "instance_id": instance_id,
            "source": "app_store_connect", "segments": [{"id": row["id"], "size_bytes": _attrs(row).get("sizeInBytes"),
                                                            "checksum": _attrs(row).get("checksum")} for row in rows],
            "note": "Download URLs are short-lived and omitted; obtain fresh URLs when downloading."}


_MAX_INLINE_BYTES = 2 * 1024 * 1024
_MAX_LOCAL_BYTES = 128 * 1024 * 1024


def _signed_download_url(value: Any) -> str:
    """Accept only a fresh URL from Apple's scoped segment response, never caller input."""
    from urllib.parse import urlsplit

    if not isinstance(value, str) or len(value) > 8192:
        raise asc_state_error("Apple did not provide a usable segment download URL", code="MALFORMED_RESPONSE")
    try:
        parsed = urlsplit(value)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise asc_state_error("Apple provided an invalid segment download URL", code="MALFORMED_RESPONSE") from None
    allowed = bool(hostname and (hostname == "apple.com" or hostname.endswith((".apple.com", ".amazonaws.com"))))
    if parsed.scheme != "https" or not allowed or port not in (None, 443) or parsed.username or parsed.password or parsed.fragment:
        raise asc_state_error("Apple provided an unsupported segment download URL", code="UNSAFE_DOWNLOAD_URL")
    return value


def _open_signed_url(url: str) -> Any:
    """Download without bearer credentials, proxies, redirects or URL-logging HTTP clients."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"}, method="GET")
    return opener.open(request, timeout=60)


def download_segment(*, app_id: str, request_id: str, report_id: str, instance_id: str, segment_id: str,
                     output_path: str | None = None) -> dict[str, Any]:
    """Download one scoped compressed segment with bounded size and checksum verification."""
    import base64
    import hashlib
    import os
    import tempfile
    from pathlib import Path

    _validate_id(segment_id, "segment_id")
    if output_path is not None and not context.get_runtime().allows_local_files:
        raise validation_error("output_path is available only in local stdio mode", field_name="output_path")
    if output_path is not None and (not isinstance(output_path, str) or not output_path.strip()):
        raise validation_error("output_path must be a non-empty path", field_name="output_path")
    rows = _segments(context.get_asc_client(), app_id, request_id, report_id, instance_id)
    segment = _require_child(rows, segment_id, "segment_id")
    attrs = _attrs(segment)
    url = _signed_download_url(attrs.get("url"))
    expected_size = attrs.get("sizeInBytes")
    checksum = attrs.get("checksum")
    if expected_size is not None and (isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size < 0):
        raise asc_state_error("Apple returned an invalid segment size", code="MALFORMED_RESPONSE")
    if checksum is not None and (not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", checksum)):
        raise asc_state_error("Apple returned an invalid segment checksum", code="MALFORMED_RESPONSE")
    limit = _MAX_LOCAL_BYTES if output_path is not None else _MAX_INLINE_BYTES
    if expected_size is not None and expected_size > limit:
        raise validation_error("segment exceeds the download limit for this output mode", field_name="output_path")
    destination = Path(output_path).expanduser() if output_path is not None else None
    if destination is not None and (not destination.name or not destination.parent.is_dir()):
        raise validation_error("output parent directory does not exist", field_name="output_path")
    md5, sha256 = hashlib.md5(), hashlib.sha256()
    size = 0
    first = b""
    # The temporary file is anonymous and never named as the destination until all checks pass.
    with tempfile.TemporaryFile(mode="w+b") as downloaded:
        try:
            with _open_signed_url(url) as response:
                if getattr(response, "status", None) != 200:
                    raise asc_state_error("Apple report download failed", code="REPORT_DOWNLOAD_FAILED")
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    if not first:
                        first = chunk[:2]
                    size += len(chunk)
                    if size > limit:
                        raise validation_error("segment exceeds the download limit for this output mode", field_name="output_path")
                    downloaded.write(chunk)
                    md5.update(chunk)
                    sha256.update(chunk)
        except ASOgenicError:
            raise
        except Exception:  # noqa: BLE001 - never leak signed URLs from unexpected transport errors
            # HTTP/URL exceptions can contain the signed URL; never attach them to tool errors or logs.
            raise asc_state_error("Apple report download failed; request a fresh segment URL", code="REPORT_DOWNLOAD_FAILED") from None
        if first != b"\x1f\x8b":
            raise asc_state_error("Apple report is not a gzip segment", code="REPORT_INTEGRITY_ERROR")
        if expected_size is not None and size != expected_size:
            raise asc_state_error("downloaded segment size does not match Apple metadata", code="REPORT_INTEGRITY_ERROR")
        if checksum is not None and md5.hexdigest() != checksum.lower():
            raise asc_state_error("downloaded segment checksum does not match Apple metadata", code="REPORT_INTEGRITY_ERROR")
        downloaded.seek(0)
        result: dict[str, Any] = {"app_id": app_id, "request_id": request_id, "report_id": report_id,
                                  "instance_id": instance_id, "segment_id": segment_id, "source": "app_store_connect",
                                  "format": "gzip", "bytes": size, "sha256": sha256.hexdigest(),
                                  "size_verified": expected_size is not None, "checksum_verified": checksum is not None}
        if destination is None:
            result["data_base64"] = base64.b64encode(downloaded.read()).decode("ascii")
        else:
            temp_name: str | None = None
            try:
                with tempfile.NamedTemporaryFile(mode="w+b", prefix=".asogenic-report-", dir=destination.parent,
                                                 delete=False) as temporary:
                    temp_name = temporary.name
                    while chunk := downloaded.read(1024 * 1024):
                        temporary.write(chunk)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                # A hard link is atomic and cannot replace an existing file or follow its symlink.
                os.link(temp_name, destination)
                result["output_path"] = str(destination)
            except FileExistsError:
                raise validation_error("output_path already exists; choose a new file", field_name="output_path") from None
            except OSError:
                raise asc_state_error("could not safely save the report locally", code="REPORT_SAVE_FAILED") from None
            finally:
                if temp_name is not None:
                    Path(temp_name).unlink(missing_ok=True)
    return result

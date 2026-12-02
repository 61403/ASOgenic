"""Bounded, explicitly vendor-scoped App Store Connect sales report downloads."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error

_REPORT_TYPES = {
    "SALES", "PRE_ORDER", "NEWSSTAND", "SUBSCRIPTION", "SUBSCRIPTION_EVENT", "SUBSCRIBER",
    "SUBSCRIPTION_OFFER_CODE_REDEMPTION", "INSTALLS", "FIRST_ANNUAL", "WIN_BACK_ELIGIBILITY",
}
_SUBTYPES = {"SUMMARY", "DETAILED", "SUMMARY_INSTALL_TYPE", "SUMMARY_TERRITORY", "SUMMARY_CHANNEL"}
_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
_INLINE_LIMIT = 2 * 1024 * 1024
_LOCAL_LIMIT = 128 * 1024 * 1024


def download_sales_report(*, vendor_number: str, report_type: str, report_subtype: str,
                          frequency: str, report_date: str | None = None,
                          version: str | None = None, output_path: str | None = None) -> dict[str, Any]:
    """Download raw compressed data. Apple reports cover a vendor, not a single app."""
    if not isinstance(vendor_number, str) or not re.fullmatch(r"[0-9]{1,32}", vendor_number):
        raise validation_error("vendor_number must contain digits only", field_name="vendor_number")
    for name, value, allowed in (("report_type", report_type, _REPORT_TYPES),
                                 ("report_subtype", report_subtype, _SUBTYPES),
                                 ("frequency", frequency, _FREQUENCIES)):
        if value not in allowed:
            raise validation_error(f"unsupported {name}", field_name=name)
    if report_date is None and frequency != "DAILY":
        raise validation_error("report_date is required for non-daily reports", field_name="report_date")
    if report_date is not None:
        try:
            if date.fromisoformat(report_date).isoformat() != report_date:
                raise ValueError("invalid date")
        except (TypeError, ValueError):
            raise validation_error("report_date must use YYYY-MM-DD", field_name="report_date") from None
    if version is not None and (not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,3}_[0-9]{1,3}", version)):
        raise validation_error("version must use Apple's format, such as 1_0", field_name="version")
    if output_path is not None and not context.get_runtime().allows_local_files:
        raise validation_error("output_path is available only in local stdio mode", field_name="output_path")
    if output_path is not None and (not isinstance(output_path, str) or not output_path.strip()):
        raise validation_error("output_path must be a non-empty path", field_name="output_path")
    destination = Path(output_path).expanduser() if output_path is not None else None
    if destination is not None and (not destination.name or not destination.parent.is_dir()):
        raise validation_error("output parent directory does not exist", field_name="output_path")
    params = {"filter[vendorNumber]": vendor_number, "filter[reportType]": report_type,
              "filter[reportSubType]": report_subtype, "filter[frequency]": frequency}
    if report_date is not None:
        params["filter[reportDate]"] = report_date
    if version is not None:
        params["filter[version]"] = version
    with tempfile.TemporaryFile(mode="w+b") as downloaded:
        size = context.get_asc_client().download_sales_report(params, downloaded,
                                  max_bytes=_LOCAL_LIMIT if destination else _INLINE_LIMIT)
        downloaded.seek(0)
        if downloaded.read(2) != b"\x1f\x8b":
            raise asc_state_error("Apple sales report is not gzip data", code="REPORT_INTEGRITY_ERROR")
        downloaded.seek(0)
        digest = hashlib.sha256()
        while chunk := downloaded.read(1024 * 1024):
            digest.update(chunk)
        downloaded.seek(0)
        result: dict[str, Any] = {"source": "app_store_connect_sales_and_trends", "scope": "vendor",
            "vendor_number": vendor_number, "report_type": report_type, "report_subtype": report_subtype,
            "frequency": frequency, "report_date": report_date, "version": version,
            "format": "gzip", "bytes": size, "sha256": digest.hexdigest(),
            "note": "Vendor report may contain data for multiple apps; report_date is the requested filter."}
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

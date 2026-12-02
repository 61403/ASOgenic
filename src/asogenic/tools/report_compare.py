"""Bounded comparison of client-supplied compressed tabular report data."""
from __future__ import annotations

import base64
import binascii
import csv
import gzip
import io
import zlib
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from asogenic.errors import validation_error

_COMPRESSED_LIMIT = 2 * 1024 * 1024
_EXPANDED_LIMIT = 32 * 1024 * 1024
_ROW_LIMIT = 100_000
_GROUP_LIMIT = 10_000


def _aggregate(data: str, *, metric: str, group_by: list[str], filters: dict[str, str],
               field_name: str) -> tuple[dict[tuple[str, ...], Decimal], int]:
    if not isinstance(data, str) or len(data) > ((_COMPRESSED_LIMIT + 2) // 3) * 4:
        raise validation_error("compressed report exceeds the input limit", field_name=field_name)
    try:
        compressed = base64.b64decode(data, validate=True)
        if len(compressed) > _COMPRESSED_LIMIT:
            raise ValueError("compressed report too large")
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            expanded = stream.read(_EXPANDED_LIMIT + 1)
        if len(expanded) > _EXPANDED_LIMIT:
            raise validation_error("decompressed report exceeds the input limit", field_name=field_name)
        text = expanded.decode("utf-8-sig")
    except (binascii.Error, EOFError, OSError, ValueError, UnicodeDecodeError, zlib.error):
        raise validation_error("report must be base64-encoded UTF-8 gzip data", field_name=field_name) from None
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t", strict=True)
    try:
        header = reader.fieldnames
        if not header or len(header) != len(set(header)) or any(not name for name in header):
            raise validation_error("report has missing or duplicate column names", field_name=field_name)
        required = {metric, *group_by, *filters}
        if not required.issubset(header):
            raise validation_error("report is missing a selected column", field_name=field_name,
                                   detail={"missing_columns": sorted(required.difference(header))})
        currency_columns = {name for name in header if "currency" in name.casefold()}
        if not currency_columns.issubset(set(group_by) | set(filters)):
            raise validation_error("include every currency column in group_by or filters", field_name="group_by",
                                   detail={"currency_columns": sorted(currency_columns)})
        totals: dict[tuple[str, ...], Decimal] = {}
        matched = 0
        for index, row in enumerate(reader, start=1):
            if index > _ROW_LIMIT:
                raise validation_error("report exceeds the row limit", field_name=field_name)
            if None in row or any(value is None for value in row.values()):
                raise validation_error("report contains a malformed row", field_name=field_name)
            if any(row[name] != value for name, value in filters.items()):
                continue
            try:
                if len(row[metric]) > 256:
                    raise InvalidOperation
                number = Decimal(row[metric])
                exponent = number.as_tuple().exponent
                if (not number.is_finite() or number.adjusted() > 100 or number.adjusted() < -100 or
                    len(number.as_tuple().digits) > 100 or not isinstance(exponent, int) or exponent < -100):
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                raise validation_error("metric column contains a non-finite or invalid number", field_name=field_name) from None
            key = tuple(row[name] for name in group_by)
            with localcontext() as decimal_context:
                decimal_context.prec = 256
                totals[key] = totals.get(key, Decimal(0)) + number
            if len(totals) > _GROUP_LIMIT:
                raise validation_error("report exceeds the group limit", field_name=field_name)
            matched += 1
    except csv.Error:
        raise validation_error("report contains malformed tab-delimited data", field_name=field_name) from None
    return totals, matched


def compare_reports(*, before_data_base64: str, after_data_base64: str, metric: str,
                    group_by: list[str], filters: dict[str, str], before_label: str,
                    after_label: str, source_label: str) -> dict[str, Any]:
    """Sum an explicitly selected additive numeric column for exact groups in two reports."""
    for name, value in (("metric", metric), ("before_label", before_label), ("after_label", after_label),
                        ("source_label", source_label)):
        if not isinstance(value, str) or not value.strip() or len(value) > 255:
            raise validation_error("value must be non-empty and at most 255 characters", field_name=name)
    if (not isinstance(group_by, list) or not group_by or len(group_by) > 20 or
        any(not isinstance(item, str) or not item or len(item) > 255 for item in group_by) or
        len(set(group_by)) != len(group_by) or metric in group_by):
        raise validation_error("group_by must contain unique column names other than the metric", field_name="group_by")
    if (not isinstance(filters, dict) or len(filters) > 20 or
        any(not isinstance(k, str) or not k or len(k) > 255 or not isinstance(v, str) or len(v) > 1000
            for k, v in filters.items())):
        raise validation_error("filters must map column names to exact text values", field_name="filters")
    before, before_count = _aggregate(before_data_base64, metric=metric, group_by=group_by,
                                       filters=filters, field_name="before_data_base64")
    after, after_count = _aggregate(after_data_base64, metric=metric, group_by=group_by,
                                    filters=filters, field_name="after_data_base64")
    rows = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, Decimal(0)), after.get(key, Decimal(0))
        with localcontext() as decimal_context:
            decimal_context.prec = 256
            change = new - old
        rows.append({"dimensions": dict(zip(group_by, key, strict=True)), "before": str(old), "after": str(new),
                     "change": str(change), "present_before": key in before, "present_after": key in after})
    return {"provenance": "client_supplied_unverified", "source_label": source_label, "metric": metric,
            "group_by": group_by, "filters": filters, "before_label": before_label, "after_label": after_label,
            "matched_rows": {"before": before_count, "after": after_count}, "groups": rows,
            "note": "Values are summed as supplied; the caller must select compatible periods and an additive metric. "
                    "Missing groups are shown as zero for arithmetic and flagged; no currency conversion is performed."}

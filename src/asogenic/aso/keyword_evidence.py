"""Validate and preserve client-provided research observations without changing scores."""
from __future__ import annotations

import math
import re
from datetime import date
from typing import Any

from asogenic.errors import validation_error

_ALLOWED = {"market", "locale", "source", "source_type", "observed_date", "term", "seed",
            "metric", "value", "scale", "relevance", "competition", "decision", "notes"}
_REQUIRED = {"market", "locale", "source", "source_type", "observed_date", "term", "metric", "value", "scale"}
_TYPES = {"apple_ads", "app_store", "third_party", "other"}


def evidence_report(observations: list[dict[str, Any]]) -> dict[str, Any]:
    if not observations or len(observations) > 500:
        raise validation_error("observations must contain between 1 and 500 records", field_name="observations")
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in observations:
        if not isinstance(row, dict) or set(row) - _ALLOWED or not _REQUIRED <= set(row):
            raise validation_error("observation fields are missing or unsupported", field_name="observations")
        for key, value in row.items():
            if key == "value":
                if isinstance(value, bool) or not isinstance(value, (str, int, float)) or (
                    isinstance(value, float) and not math.isfinite(value)
                ) or (isinstance(value, str) and (not value.strip() or len(value) > 256)):
                    raise validation_error("observation value must be a finite number or short text", field_name="observations")
            elif not isinstance(value, str) or not value.strip() or len(value) > (2000 if key == "notes" else 256):
                raise validation_error("observation text fields must be non-empty and bounded", field_name="observations")
        if not re.fullmatch(r"[A-Z]{2}", row["market"]):
            raise validation_error("market must be an uppercase two-letter country or region code", field_name="observations")
        if row["source_type"] not in _TYPES:
            raise validation_error("unsupported source_type", field_name="observations")
        try:
            parsed_date = date.fromisoformat(row["observed_date"])
            if parsed_date.isoformat() != row["observed_date"]:
                raise ValueError("date must use YYYY-MM-DD")
        except ValueError as exc:
            raise validation_error("observed_date must use YYYY-MM-DD", field_name="observations") from exc
        # Preserve the original value, source label, metric and scale. In particular, an Ads
        # ordinal or a campaign performance metric is never converted into our popularity score.
        groups.setdefault(row["market"], []).append(dict(row))
    return {"markets": [{"market": market, "observations": groups[market]} for market in sorted(groups)],
            "source": "client_supplied_unverified", "observations_count": len(observations),
            "note": "Sources, scales and values are supplied by the client and are not verified or "
                    "converted into ASOgenic popularity estimates. Metrics from different sources, "
                    "scales, markets and dates are not directly comparable."}

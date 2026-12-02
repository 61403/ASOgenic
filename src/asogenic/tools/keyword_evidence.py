"""Build a research evidence report and optionally compare one signed research pool."""
from __future__ import annotations

from typing import Any

from asogenic import pool_signing
from asogenic.aso.keyword_evidence import evidence_report
from asogenic.aso.listing_tokenizer import normalise


def prepare_keyword_evidence(*, observations: list[dict[str, Any]], pool: dict[str, Any] | None = None) -> dict[str, Any]:
    result = evidence_report(observations)
    if pool is None:
        return result
    verified = pool_signing.verify(pool)
    provenance = verified.get("research_provenance")
    # Earlier signed pools may have no source/date/market information; do not infer it.
    if not isinstance(provenance, dict) or not provenance.get("market"):
        result["pool_comparison"] = {"status": "unavailable", "reason": "signed pool has no market provenance"}
        return result
    market = provenance["market"]
    locale = verified.get("locale_id")
    terms = {normalise(item["term"]): item for item in verified.get("terms", [])}
    comparisons = []
    for group in result["markets"]:
        for row in group["observations"]:
            if row["market"] != market or row["locale"] != locale:
                continue
            item = terms.get(normalise(row["term"]))
            if item is not None:
                comparisons.append({"market": market, "locale": locale, "term": row["term"],
                                    "observation_metric": row["metric"], "observation_value": row["value"],
                                    "observation_scale": row["scale"], "observation_source": row["source"],
                                    "observation_date": row["observed_date"],
                                    "asogenic_estimate": item["popularity"],
                                    "estimate_source": "asogenic_estimate", "estimate_scale": "0-100",
                                    "estimate_researched_at": provenance.get("researched_at")})
    result["pool_comparison"] = {"status": "matched" if comparisons else "no_matching_terms",
                                 "market": market, "locale": locale, "comparisons": comparisons,
                                 "note": "Values are shown separately; they are not converted or ranked together."}
    return result

"""Evidence-gated, non-mutating observations for an Apple Ads search report."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _inventory(result: dict[str, Any], *, require_match_type: bool, normalise: Callable[[str], str]) -> bool:
    if result.get("complete") is not True or result.get("status") not in {"available", "empty"}:
        return False
    rows = result.get("rows")
    return isinstance(rows, list) and all(
        isinstance(row, dict) and isinstance(row.get("text"), str) and bool(normalise(row["text"])) and
        (not require_match_type or (isinstance(row.get("matchType"), str) and
                                    row["matchType"] in {"EXACT", "BROAD"})) for row in rows
    )


def candidate_findings(*, terms: list[dict[str, Any]], campaigns: dict[str, Any],
                       targeting: dict[str, Any], normalise: Callable[[str], str]) -> list[dict[str, Any]]:
    """Make scoped review candidates, never recommendations to change campaigns automatically."""
    findings: list[dict[str, Any]] = []
    for term in terms:
        text = term["term"]
        key = normalise(text)
        observations = term["observations"]
        suggestions = [o for o in observations if o["source"] in {
            "apple_ads_keyword_suggestions", "apple_ads_phrase_suggestions"}]
        paid = [o for o in observations if o["source"] == "apple_ads_paid_search_terms"]
        converting = []
        for observation in paid:
            metrics = observation["data"].get("totalMetrics")
            installs = _count(metrics.get("totalInstalls")) if isinstance(metrics, dict) else None
            if installs is not None and installs > 0:
                converting.append(observation)
        if term["metadata_coverage"]["status"] == "no_literal_match" and (suggestions or converting):
            findings.append({"kind": "metadata_candidate", "term": text,
                "evidence_sources": sorted({o["source"] for o in suggestions + converting}),
                "scope": "selected localization", "reason": "No literal match in the selected metadata; review relevance and field limits.",
                "note": "Suggestion storefronts may be unverified; literal matching does not prove indexing."})
        for observation in paid:
            scope = observation["scope"]
            campaign_id = scope["campaign_id"]
            campaign = campaigns.get(campaign_id, {})
            inventory = targeting.get(campaign_id, {})
            metrics = observation["data"].get("totalMetrics")
            metadata = observation["data"].get("metadata")
            if not isinstance(metrics, dict) or not isinstance(metadata, dict):
                continue
            installs, taps = _count(metrics.get("totalInstalls")), _count(metrics.get("taps"))
            other = [o for o in paid if o["scope"].get("campaign_id") == campaign_id]
            # Do not infer a zero-install result if another observed row for this term has
            # installs or an unknown count. Reports may suppress low-volume observations.
            other_installs = [(_count(o["data"].get("totalMetrics", {}).get("totalInstalls"))
                               if isinstance(o["data"].get("totalMetrics"), dict) else None) for o in other]
            negatives = [inventory.get("CAMPAIGN_NEGATIVES", {}), inventory.get("AD_GROUP_NEGATIVES", {})]
            negatives_known = all(_inventory(part, require_match_type=False, normalise=normalise) for part in negatives)
            no_literal_negative = negatives_known and not any(
                normalise(row["text"]) == key for part in negatives for row in part["rows"])
            keyword_inventory = inventory.get("KEYWORDS", {})
            keywords_known = _inventory(keyword_inventory, require_match_type=True, normalise=normalise)
            no_exact = keywords_known and not any(normalise(row["text"]) == key and row["matchType"] == "EXACT"
                                                  for row in keyword_inventory["rows"])
            keyword = metadata.get("keyword")
            broad = isinstance(keyword, dict) and keyword.get("matchType") == "BROAD"
            if installs is not None and installs > 0 and broad and no_exact and no_literal_negative:
                findings.append({"kind": "review_exact_target", "term": text, "campaign_id": campaign_id,
                    "ad_group_id": metadata.get("adGroupId"),
                    "country": scope["country"], "start": scope["start"], "end": scope["end"],
                    "evidence": {"total_installs": installs, "source_match_type": "BROAD"},
                    "reason": "A broad-matched observation has installs, with no literal exact target or exclusion in this campaign inventory.",
                    "note": "Review targeting, broader exclusions, economics and all other campaigns before any change."})
            if (taps is not None and taps >= 10 and installs == 0 and other_installs and
                    all(value == 0 for value in other_installs) and campaign.get("complete") is True and no_literal_negative):
                findings.append({"kind": "review_negative_candidate", "term": text, "campaign_id": campaign_id,
                    "ad_group_id": metadata.get("adGroupId"),
                    "country": scope["country"], "start": scope["start"], "end": scope["end"],
                    "evidence": {"observed_row_taps": taps, "observed_total_installs": 0},
                    "reason": "An observed row has at least 10 taps and zero installs, with no literal exclusion in this campaign inventory.",
                    "note": "This is not proof of zero suppressed activity or profitability; review all data and broader match behavior."})
    return findings

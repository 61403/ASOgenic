"""Read-only, source-preserving comparison of an ASC localization with Apple Ads evidence."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from asogenic import context
from asogenic.aso.listing_tokenizer import normalise
from asogenic.errors import ASOgenicError, asc_state_error, validation_error
from asogenic.tools import apple_ads, search_advice

_MAX_PAGES = 3
_PAGE_SIZE = 100


def _collect(fetch: Callable[[int], dict[str, Any]]) -> dict[str, Any]:
    """Keep partial pages and distinguish empty results from failed or truncated queries."""
    rows: list[dict[str, Any]] = []
    offset = 0
    for _ in range(_MAX_PAGES):
        try:
            page = fetch(offset)
        except ASOgenicError as exc:
            return {"status": "partial" if rows else "unavailable", "rows": rows, "complete": False,
                    "error_code": exc.code, "next_offset": offset}
        incoming, pagination = page.get("rows"), page.get("pagination")
        if not isinstance(incoming, list) or any(not isinstance(row, dict) for row in incoming) or not isinstance(pagination, dict):
            return {"status": "partial" if rows else "unavailable", "rows": rows, "complete": False,
                    "error_code": "ADS_MALFORMED_RESPONSE", "next_offset": offset}
        rows.extend(incoming)
        next_offset = pagination.get("next_offset")
        if next_offset is None:
            return {"status": "available" if rows else "empty", "rows": rows, "complete": True, "next_offset": None}
        if isinstance(next_offset, bool) or not isinstance(next_offset, int) or next_offset <= offset:
            return {"status": "partial" if rows else "unavailable", "rows": rows, "complete": False,
                    "error_code": "ADS_MALFORMED_PAGINATION", "next_offset": None}
        offset = next_offset
    return {"status": "partial", "rows": rows, "complete": False, "next_offset": offset,
            "error_code": "PAGE_LIMIT"}


def _comparison(value: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", normalise(value), flags=re.UNICODE).split())


def _coverage(term: str, fields: dict[str, str | None]) -> dict[str, Any]:
    key = _comparison(term)
    matches = []
    missing = []
    for name, value in fields.items():
        if value is None:
            missing.append(name)
            continue
        parts = value.split(",") if name == "keywords" else [value]
        if key and any(f" {key} " in f" {_comparison(part)} " for part in parts):
            matches.append(name)
    return {"literal_matches": matches, "missing_fields": missing,
            "status": "matched" if matches else "unknown" if missing else "no_literal_match"}


def search_evidence_report(*, app_id: str, platform: str, locale: str, ad_account_id: str,
                           country: str, genre: str, popularity_start: str, popularity_end: str,
                           performance_start: str, performance_end: str, seeds: list[str],
                           campaign_ids: list[str] | None = None) -> dict[str, Any]:
    """Collect selected Apple sources and preserve their original scopes and evidence."""
    apple_ads._id(ad_account_id, "ad_account_id")
    apple_ads._market(country)
    if not isinstance(genre, str) or genre not in apple_ads._GENRES:
        raise validation_error("unsupported Apple Ads genre", field_name="genre")
    week_start, week_end = apple_ads._period(popularity_start, popularity_end)
    if week_start.weekday() != 6 or week_end != week_start + timedelta(days=6):
        raise validation_error("popularity dates must be one Sunday-through-Saturday week", field_name="popularity_start")
    first, last = apple_ads._period(performance_start, performance_end)
    if (last - first).days >= 30:
        raise validation_error("performance dates cannot span more than 30 days", field_name="performance_end")
    if (not isinstance(seeds, list) or len(seeds) > 50 or
        any(not isinstance(term, str) or not term.strip() or len(term) > 255 for term in seeds)):
        raise validation_error("seeds must contain at most 50 non-empty strings", field_name="seeds")
    campaigns = campaign_ids if campaign_ids is not None else []
    if not isinstance(campaigns, list) or len(campaigns) > 5:
        raise validation_error("campaign_ids must contain at most five IDs", field_name="campaign_ids")
    for identifier in campaigns:
        apple_ads._id(identifier, "campaign_ids")
    if len(set(campaigns)) != len(campaigns):
        raise validation_error("campaign_ids must be unique", field_name="campaign_ids")
    if not isinstance(locale, str) or not locale.strip() or len(locale) > 100:
        raise validation_error("locale must be non-empty", field_name="locale")
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if not isinstance(resolved.app_id, str) or not re.fullmatch(r"[0-9]{1,32}", resolved.app_id):
        raise asc_state_error("the selected App Store Connect app has no usable numeric Apple ID", code="APP_ID_UNVERIFIED")
    adam_id = resolved.app_id
    source = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id).get(locale)
    if source is None:
        raise asc_state_error("the selected locale has no App Store Connect metadata", code="NOT_FOUND")
    fields: dict[str, str | None] = {
        "name": source.name if source.app_info_localization_id is not None else None,
        "subtitle": source.subtitle if source.app_info_localization_id is not None else None,
        "keywords": source.keywords if source.version_localization_id is not None else None,
    }
    metadata = {"source": "app_store_connect", "app_id": app_id, "apple_id": adam_id, "platform": platform,
                "locale": locale, "app_info_id": resolved.app_info_id, "version_id": resolved.version_id,
                "app_info_localization_id": source.app_info_localization_id,
                "version_localization_id": source.version_localization_id, "fields": fields}
    common = {"ad_account_id": ad_account_id, "country": country}
    sources: dict[str, Any] = {}
    sources["popularity"] = _collect(lambda offset: apple_ads.popularity(**common, genre=genre, start=popularity_start,
                                      end=popularity_end, offset=offset, page_size=_PAGE_SIZE))
    sources["suggestions"] = _collect(lambda offset: apple_ads.suggestions(**common, adam_id=adam_id, terms=seeds,
                                       offset=offset, page_size=_PAGE_SIZE))
    sources["phrase_suggestions"] = _collect(lambda offset: apple_ads.phrase_suggestions(ad_account_id=ad_account_id,
                                               adam_id=adam_id, offset=offset, page_size=_PAGE_SIZE))
    sources["impression_share"] = _collect(lambda offset: apple_ads.impression_share(**common, adam_id=adam_id,
                                            start=performance_start, end=performance_end, offset=offset, page_size=_PAGE_SIZE))
    sources["eligibility"] = _collect(lambda offset: apple_ads.app_eligibility(**common, adam_id=adam_id,
                                        offset=offset, page_size=_PAGE_SIZE))
    try:
        cpa = apple_ads.target_cpa_suggestion(**common, adam_id=adam_id)
        cpa_status = {"status": cpa["status"], "complete": True}
    except ASOgenicError as exc:
        cpa = {"suggestion": None}
        cpa_status = {"status": "unavailable", "complete": False, "error_code": exc.code}
    recommendations: dict[str, Any] = {}
    for recommendation_type in ("DAILY_BUDGET", "TARGET_CPA"):
        def recommendation_page(offset: int, kind: str = recommendation_type) -> dict[str, Any]:
            return apple_ads.recommendations(ad_account_id=ad_account_id, adam_id=adam_id,
                                              recommendation_type=kind, offset=offset, page_size=_PAGE_SIZE)
        recommendations[recommendation_type] = _collect(recommendation_page)
    sources["recommendations"] = recommendations
    campaign_sources: dict[str, Any] = {}
    targeting_sources: dict[str, Any] = {}
    for campaign_id in campaigns:
        try:
            identity = apple_ads.campaign(ad_account_id=ad_account_id, campaign_id=campaign_id)
        except ASOgenicError as exc:
            campaign_sources[campaign_id] = {"status": "unavailable", "complete": False, "error_code": exc.code, "rows": []}
            targeting_sources[campaign_id] = {kind: {"status": "unavailable", "complete": False, "error_code": exc.code, "rows": []}
                                           for kind in ("KEYWORDS", "CAMPAIGN_NEGATIVES", "AD_GROUP_NEGATIVES")}
            continue
        if identity["promoted_object_type"] != "APPSTORE_APP" or identity["promoted_object_id"] != adam_id:
            campaign_sources[campaign_id] = {"status": "unavailable", "complete": False,
                                             "error_code": "CAMPAIGN_APP_MISMATCH", "rows": []}
            targeting_sources[campaign_id] = {kind: {"status": "unavailable", "complete": False,
                                           "error_code": "CAMPAIGN_APP_MISMATCH", "rows": []}
                                           for kind in ("KEYWORDS", "CAMPAIGN_NEGATIVES", "AD_GROUP_NEGATIVES")}
            continue
        def search_page(offset: int, cid: str = campaign_id) -> dict[str, Any]:
            return apple_ads.search_term_report(ad_account_id=ad_account_id, campaign_id=cid,
                start=performance_start, end=performance_end, group_by_country=True, offset=offset, page_size=_PAGE_SIZE)
        result = _collect(search_page)
        result["campaign"] = identity
        campaign_sources[campaign_id] = result
        targeting_sources[campaign_id] = {}
        for kind in ("KEYWORDS", "CAMPAIGN_NEGATIVES", "AD_GROUP_NEGATIVES"):
            def targeting_page(offset: int, cid: str = campaign_id, target_kind: str = kind) -> dict[str, Any]:
                return apple_ads.campaign_targeting(ad_account_id=ad_account_id, campaign_id=cid,
                                                   kind=target_kind, offset=offset, page_size=_PAGE_SIZE)
            targeting_sources[campaign_id][kind] = _collect(targeting_page)
    sources["campaign_search_terms"] = campaign_sources
    terms: dict[str, dict[str, Any]] = {}
    unattributed: dict[str, int] = {}

    def add(term: Any, source_name: str, row: dict[str, Any], scope: dict[str, Any]) -> None:
        if not isinstance(term, str) or not term.strip() or len(term) > 255 or not _comparison(term):
            unattributed[source_name] = unattributed.get(source_name, 0) + 1
            return
        key = _comparison(term)
        if key not in terms:
            terms[key] = {"term": term, "metadata_coverage": _coverage(term, fields), "observations": []}
        terms[key]["observations"].append({"source": source_name, "scope": scope, "data": row})

    week_scope = {"country": country, "genre": genre, "start": popularity_start, "end": popularity_end, "timezone": "UTC"}
    paid_scope = {"country": country, "start": performance_start, "end": performance_end, "timezone": "UTC"}
    for row in sources["popularity"]["rows"]:
        add(row.get("searchTerm"), "apple_ads_search_term_popularity", row, week_scope)
    for row in sources["suggestions"]["rows"]:
        add(row.get("text"), "apple_ads_keyword_suggestions", row,
            {"requested_country": country, "apple_id": adam_id, "note": "Suggestion rows do not identify a storefront."})
    for row in sources["phrase_suggestions"]["rows"]:
        add(row.get("phrase"), "apple_ads_phrase_suggestions", row,
            {"apple_id": adam_id, "note": "Phrase suggestions are app-scoped but do not identify a storefront."})
    for row in sources["impression_share"]["rows"]:
        add(row.get("searchTerm"), "apple_ads_paid_impression_share", row, paid_scope)
    for campaign_id, result in campaign_sources.items():
        for row in result["rows"]:
            metadata_row = row.get("metadata") if isinstance(row, dict) else None
            market = metadata_row.get("countryOrRegion") if isinstance(metadata_row, dict) else None
            if market != country:
                key = "campaign_country_missing" if market is None else "campaign_other_country"
                unattributed[key] = unattributed.get(key, 0) + 1
                if market is None:
                    result["status"] = "partial"
                    result["complete"] = False
                    result["error_code"] = "CAMPAIGN_COUNTRY_UNVERIFIED"
                continue
            assert isinstance(metadata_row, dict)
            add(metadata_row.get("searchTermText"), "apple_ads_paid_search_terms", row,
                {"country": country, "campaign_id": campaign_id, "start": performance_start,
                 "end": performance_end, "timezone": "ORTZ"})
    for campaign_id, group in targeting_sources.items():
        for kind, result in group.items():
            for row in result["rows"]:
                add(row.get("text"), "apple_ads_targeting_" + kind.lower(), row,
                    {"campaign_id": campaign_id, "note": "Campaign targeting is not market-specific evidence."})
    source_summary = {name: {key: value for key, value in source_data.items() if key != "rows"}
                      for name, source_data in sources.items() if name not in {"recommendations", "campaign_search_terms"}}
    source_summary["recommendations"] = {kind: {key: value for key, value in result.items() if key != "rows"}
                                         for kind, result in recommendations.items()}
    source_summary["campaign_search_terms"] = {cid: {key: value for key, value in result.items() if key != "rows"}
                                                for cid, result in campaign_sources.items()}
    source_summary["target_cpa_suggestion"] = cpa_status
    source_summary["campaign_targeting"] = {cid: {kind: {key: value for key, value in result.items() if key != "rows"}
                                                  for kind, result in group.items()} for cid, group in targeting_sources.items()}
    ordered_terms = sorted(terms.values(), key=lambda row: _comparison(row["term"]))
    findings = search_advice.candidate_findings(terms=ordered_terms, campaigns=campaign_sources,
                                               targeting=targeting_sources, normalise=_comparison)
    return {"schema_version": 1, "generated_at": datetime.now(UTC).isoformat(), "metadata": metadata,
            "ad_account_id": ad_account_id, "sources": source_summary,
            "recommendations": {kind: result["rows"] for kind, result in recommendations.items()},
            "target_cpa_suggestion": cpa["suggestion"], "eligibility": sources["eligibility"]["rows"],
            "terms": ordered_terms, "unattributed_rows": unattributed, "advisory_findings": findings,
            "note": "Normalized literal metadata matches do not prove indexing. Apple Ads popularity, paid share and paid performance "
                    "have different scopes and scales; completeness refers to pagination and verifiable market labels, "
                    "not unsuppressed demand. Missing or suppressed data is not zero. No campaign or metadata changes were made."}

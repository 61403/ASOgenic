"""Read-only Apple Ads Platform API research using a separately supplied local access token."""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

import httpx

from asogenic import context
from asogenic.errors import apple_ads_auth_error, asc_state_error, validation_error
from asogenic.services.apple_ads_auth import local_ads_tokens

_ADS_URL = "https://api.ads.apple.com"
_MAX_RESPONSE = 4 * 1024 * 1024
_GENRES = {"BUSINESS", "EDUCATION", "ENTERTAINMENT", "FINANCE", "FOOD_DRINK", "GAMES",
           "HEALTH_FITNESS", "LIFESTYLE", "NEW_PUBLICATION", "PHOTO_VIDEO", "PRODUCTIVITY_UTILITIES",
           "SHOPPING", "SOCIAL_NETWORKING", "SPORTS", "TRAVEL"}
_PATHS = {"popularity": "/v1/insights/apps/search-term-popularity/query",
          "impression_share": "/v1/insights/apps/impression-share/query",
          "suggestions": "/v1/suggestions/keywords/query",
          "phrase_suggestions": "/v1/suggestions/phrases/query",
          "target_cpa_suggestion": "/v1/suggestions/target-cpas/query",
          "eligibility": "/v1/eligibilities/apps/query",
          "keywords": "/v1/keywords/query",
          "negative_keywords": "/v1/negative-keywords/query",
          "search_terms": "/v1/reports/apps/searchterms/query",
          "daily_budget": "/v1/recommendations/daily-budgets/query",
          "target_cpa": "/v1/recommendations/target-cpas/query"}


def _token() -> str:
    # Never fall back to a deployment-wide credential in the multi-tenant server.
    runtime = context.get_runtime()
    tenant_id = context.resolve_tenant_id()
    if runtime.allows_local_files and tenant_id == context.LOCAL_TENANT_ID:
        return local_ads_tokens.get_token()
    provider = getattr(runtime, "get_ads_token", None)
    if not callable(provider) or tenant_id == context.LOCAL_TENANT_ID:
        raise apple_ads_auth_error(
            "Apple Ads credentials are not configured for this account",
            is_credential_error=False,
            hint="connect Apple Ads credentials for this account, then retry the query",
        )
    token: str = provider(tenant_id)
    return token


def _invalidate_token(token: str) -> None:
    runtime = context.get_runtime()
    tenant_id = context.resolve_tenant_id()
    if runtime.allows_local_files and tenant_id == context.LOCAL_TENANT_ID:
        local_ads_tokens.invalidate(token)
    else:
        invalidate = getattr(runtime, "invalidate_ads_token", None)
        if callable(invalidate):
            invalidate(tenant_id, token)


def _id(value: str, field: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,32}", value):
        raise validation_error(f"{field} must contain digits only", field_name=field)


def _market(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{2}", value):
        raise validation_error("country must be an uppercase two-letter country or region code", field_name="country")


def _period(start: str, end: str) -> tuple[date, date]:
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first.isoformat() != start or last.isoformat() != end or first > last:
            raise ValueError("invalid dates")
    except (TypeError, ValueError):
        raise validation_error("start and end must be ordered YYYY-MM-DD dates", field_name="start") from None
    return first, last


def _page(offset: int, page_size: int) -> dict[str, int]:
    if (isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 1_000_000 or
        isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 1000):
        raise validation_error("offset must be 0–1000000 and page_size must be 1–1000", field_name="pagination")
    return {"offset": offset, "pageSize": page_size}


def _request(method: str, path: str, account: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    _id(account, "ad_account_id")
    token = _token()
    # Endpoint names are fixed by this module. No caller path, host, redirect, or mutation.
    with httpx.Client(base_url=_ADS_URL, timeout=30, follow_redirects=False, trust_env=False) as client:
        try:
            with client.stream(method, path, json=body, headers={"Authorization": f"Bearer {token}",
                    "X-AP-Context": f"adAccountId={account};", "Accept": "application/json",
                    "Accept-Encoding": "identity"}) as response:
                if response.status_code in (401, 403):
                    if response.status_code == 401:
                        _invalidate_token(token)
                    raise apple_ads_auth_error(
                        f"Apple Ads rejected the access token or account permissions ({response.status_code})",
                        hint="check that the Apple Ads credential is valid and has access to the requested ad account",
                    )
                if response.status_code != 200:
                    raise asc_state_error("Apple Ads query failed", code=f"ADS_HTTP_{response.status_code}",
                                          detail={"status_code": response.status_code})
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise asc_state_error("Apple Ads returned an unsupported content encoding", code="ADS_MALFORMED_RESPONSE")
                raw = bytearray()
                for chunk in response.iter_raw(chunk_size=65536):
                    raw.extend(chunk)
                    if len(raw) > _MAX_RESPONSE:
                        raise asc_state_error("Apple Ads response exceeds the size limit", code="ADS_RESPONSE_TOO_LARGE")
        except httpx.HTTPError:
            raise asc_state_error("Apple Ads request failed", code="ADS_TRANSPORT_ERROR") from None
    try:
        decoded = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise asc_state_error("Apple Ads returned invalid JSON", code="ADS_MALFORMED_RESPONSE") from None
    if not isinstance(decoded, dict):
        raise asc_state_error("Apple Ads returned a malformed response", code="ADS_MALFORMED_RESPONSE")
    if decoded.get("error") is not None:
        raise asc_state_error("Apple Ads returned an error in the response", code="ADS_PROVIDER_ERROR")
    if "result" not in decoded:
        raise asc_state_error("Apple Ads returned a malformed response", code="ADS_MALFORMED_RESPONSE")
    return decoded


def _query(kind: str, account: str, body: dict[str, Any]) -> dict[str, Any]:
    return _request("POST", _PATHS[kind], account, body)


def campaign(*, ad_account_id: str, campaign_id: str) -> dict[str, Any]:
    """Read the campaign identity so callers can prove its app and account scope."""
    _id(campaign_id, "campaign_id")
    response = _request("GET", f"/v1/campaigns/{campaign_id}", ad_account_id)
    result = response["result"]
    if (not isinstance(result, dict) or str(result.get("id")) != campaign_id or
        str(result.get("adAccountId")) != ad_account_id or not isinstance(result.get("promotedObjectId"), str) or
        not isinstance(result.get("promotedObjectType"), str)):
        raise asc_state_error("Apple Ads returned a malformed or unrelated campaign", code="ADS_MALFORMED_RESPONSE")
    return {"source": "apple_ads_platform_api_v1", "ad_account_id": ad_account_id, "campaign_id": campaign_id,
            "promoted_object_id": result["promotedObjectId"], "promoted_object_type": result["promotedObjectType"],
            "name": result.get("name"), "status": result.get("status")}


def _result(kind: str, account: str, body: dict[str, Any], *, note: str) -> dict[str, Any]:
    response = _query(kind, account, body)
    result = response["result"]
    rows = result.get("rows") if isinstance(result, dict) else result
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise asc_state_error("Apple Ads returned malformed query rows", code="ADS_MALFORMED_RESPONSE")
    requested = body["pagination"]
    pagination = response.get("pagination")
    total = pagination.get("totalCount") if isinstance(pagination, dict) else None
    if total is not None and (isinstance(total, bool) or not isinstance(total, int) or total < 0):
        raise asc_state_error("Apple Ads returned malformed pagination", code="ADS_MALFORMED_RESPONSE")
    if len(rows) > requested["pageSize"]:
        raise asc_state_error("Apple Ads returned too many rows", code="ADS_MALFORMED_RESPONSE")
    if total is not None and ((rows and requested["offset"] + len(rows) > total) or
                              (not rows and requested["offset"] < total)):
        raise asc_state_error("Apple Ads returned inconsistent pagination", code="ADS_MALFORMED_RESPONSE")
    filters = {item["field"]: item.get("value") for item in body["filters"]}
    for row in rows:
        if kind in {"popularity", "impression_share"} and row.get("countryOrRegion") != filters["countryOrRegion"]:
            raise asc_state_error("Apple Ads returned a row outside the requested country", code="ADS_MALFORMED_RESPONSE")
        if kind == "popularity" and row.get("genre") != filters["genre"]:
            raise asc_state_error("Apple Ads returned a row outside the requested genre", code="ADS_MALFORMED_RESPONSE")
        if kind == "impression_share" and str(row.get("promotedObjectId")) != filters["promotedObjectId"][0]:
            raise asc_state_error("Apple Ads returned a row outside the requested app", code="ADS_MALFORMED_RESPONSE")
        if kind in {"daily_budget", "target_cpa"} and (str(row.get("promotedObjectId")) != filters["promotedObjectId"][0]
              or row.get("promotedObjectType") != "APPSTORE_APP"):
            raise asc_state_error("Apple Ads returned a recommendation outside the requested app", code="ADS_MALFORMED_RESPONSE")
        if kind == "eligibility" and (str(row.get("adamId")) != str(filters["adamId"]) or
                                      row.get("countryOrRegion") != filters["countryOrRegion"]):
            raise asc_state_error("Apple Ads returned eligibility outside the requested scope", code="ADS_MALFORMED_RESPONSE")
        if kind in {"keywords", "negative_keywords"}:
            if str(row.get("campaignId")) != str(filters["campaignId"]) or str(row.get("adAccountId")) != account:
                raise asc_state_error("Apple Ads returned targeting outside the requested campaign", code="ADS_MALFORMED_RESPONSE")
            if kind == "negative_keywords":
                operator = next(item["operator"] for item in body["filters"] if item["field"] == "adGroupId")
                if (operator == "IS_NULL" and row.get("adGroupId") is not None) or (
                    operator == "IS_NOT_NULL" and row.get("adGroupId") is None):
                    raise asc_state_error("Apple Ads returned a negative keyword outside the requested level", code="ADS_MALFORMED_RESPONSE")
        if kind == "search_terms":
            metadata = row.get("metadata")
            if (not isinstance(metadata, dict) or str(metadata.get("campaignId")) != filters["campaignId"] or
                str(metadata.get("adAccountId")) != account or
                ("adGroupId" in filters and str(metadata.get("adGroupId")) != filters["adGroupId"])):
                raise asc_state_error("Apple Ads returned a report row outside the requested campaign", code="ADS_MALFORMED_RESPONSE")
    next_offset = requested["offset"] + len(rows) if rows and (total is None or requested["offset"] + len(rows) < total) else None
    return {"source": "apple_ads_platform_api_v1", "ad_account_id": account, "query": body,
            "rows": rows, "pagination": {"offset": requested["offset"], "page_size": requested["pageSize"],
                                          "total_count": total, "next_offset": next_offset}, "note": note}


def popularity(*, ad_account_id: str, country: str, genre: str, start: str, end: str,
               granularity: str = "WEEKLY_SUN_SAT", offset: int = 0, page_size: int = 100) -> dict[str, Any]:
    _market(country)
    if genre not in _GENRES:
        raise validation_error("unsupported Apple Ads genre", field_name="genre")
    first, _ = _period(start, end)
    if granularity not in {"WEEKLY_SUN_SAT", "MONTHLY"}:
        raise validation_error("granularity must be WEEKLY_SUN_SAT or MONTHLY", field_name="granularity")
    if granularity == "WEEKLY_SUN_SAT" and first.weekday() != 6:
        raise validation_error("weekly start must be a Sunday", field_name="start")
    body = {"filters": [{"field": "countryOrRegion", "operator": "EQUALS", "value": country},
                        {"field": "genre", "operator": "EQUALS", "value": genre}],
            "timeRange": {"start": start, "end": end, "granularity": granularity},
            "fields": ["rankInGenre", "searchPopularityInGenre", "searchPopularity1to100", "searchPopularity1to5"],
            "sorting": [{"field": "rankInGenre", "order": "ASC"}], "pagination": _page(offset, page_size)}
    return _result("popularity", ad_account_id, body, note="Apple's relative popularity scales and genre rank are distinct from ASOgenic estimates; periods are UTC.")


def impression_share(*, ad_account_id: str, adam_id: str, country: str, start: str, end: str,
                     report_type: str = "ALL_SLOTS", offset: int = 0, page_size: int = 100) -> dict[str, Any]:
    _id(adam_id, "adam_id")
    _market(country)
    first, last = _period(start, end)
    if (last - first).days >= 30:
        raise validation_error("daily impression-share range cannot exceed 30 days", field_name="end")
    if report_type not in {"ALL_SLOTS", "FIRST_SLOT"}:
        raise validation_error("report_type must be ALL_SLOTS or FIRST_SLOT", field_name="report_type")
    body = {"filters": [{"field": "promotedObjectId", "operator": "IN", "value": [adam_id]},
                        {"field": "countryOrRegion", "operator": "EQUALS", "value": country}],
            "options": {"impressionShareReportType": report_type},
            "timeRange": {"start": start, "end": end, "granularity": "DAILY"},
            "pagination": _page(offset, page_size)}
    return _result("impression_share", ad_account_id, body, note="Paid impression share, not organic ranking; Apple suppresses low-volume search terms and encodes >90% as a range.")


def suggestions(*, ad_account_id: str, adam_id: str, country: str, terms: list[str],
                offset: int = 0, page_size: int = 100) -> dict[str, Any]:
    _id(adam_id, "adam_id")
    _market(country)
    if (not isinstance(terms, list) or len(terms) > 50 or
        any(not isinstance(term, str) or not term.strip() or len(term) > 255 for term in terms)):
        raise validation_error("terms must contain at most 50 non-empty strings", field_name="terms")
    filters = [{"field": "promotedObjectId", "operator": "EQUALS", "value": [adam_id]},
               {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]},
               {"field": "countriesOrRegions", "operator": "IN", "value": [country]}]
    if terms:
        filters.append({"field": "terms", "operator": "IN", "value": terms})
    return _result("suggestions", ad_account_id, {"filters": filters, "pagination": _page(offset, page_size)},
                   note="Apple Ads suggestions and their relative popularity are not organic rankings or ASOgenic estimates.")


def recommendations(*, ad_account_id: str, adam_id: str, recommendation_type: str,
                    offset: int = 0, page_size: int = 100) -> dict[str, Any]:
    _id(adam_id, "adam_id")
    kinds = {"DAILY_BUDGET": "daily_budget", "TARGET_CPA": "target_cpa"}
    if recommendation_type not in kinds:
        raise validation_error("recommendation_type must be DAILY_BUDGET or TARGET_CPA", field_name="recommendation_type")
    body = {"filters": [{"field": "promotedObjectId", "operator": "EQUALS", "value": [adam_id]},
                        {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]},
                        {"field": "state", "operator": "EQUALS", "value": ["AVAILABLE"]}],
            "pagination": _page(offset, page_size)}
    return _result(kinds[recommendation_type], ad_account_id, body,
                   note="Apple Ads recommendations are advisory; this query does not apply or dismiss them.")


def phrase_suggestions(*, ad_account_id: str, adam_id: str, offset: int = 0,
                       page_size: int = 100) -> dict[str, Any]:
    """Query app-specific phrases; Apple does not scope this route to a storefront."""
    _id(adam_id, "adam_id")
    filters = [{"field": "promotedObjectId", "operator": "EQUALS", "value": [adam_id]},
               {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]},
               {"field": "queryType", "operator": "EQUALS", "value": ["SUGGESTION"]}]
    return _result("phrase_suggestions", ad_account_id, {"filters": filters, "pagination": _page(offset, page_size)},
                   note="Apple phrase suggestions are app-scoped but do not identify a storefront; popularity is relative.")


def app_eligibility(*, ad_account_id: str, adam_id: str, country: str, offset: int = 0,
                    page_size: int = 100) -> dict[str, Any]:
    _id(adam_id, "adam_id")
    _market(country)
    body = {"filters": [{"field": "adamId", "operator": "EQUALS", "value": int(adam_id)},
                        {"field": "countryOrRegion", "operator": "EQUALS", "value": country}],
            "pagination": _page(offset, page_size)}
    return _result("eligibility", ad_account_id, body,
                   note="Eligibility is scoped to the app, market, placement and device; missing rows do not establish ineligibility.")


def campaign_targeting(*, ad_account_id: str, campaign_id: str, kind: str, offset: int = 0,
                       page_size: int = 100) -> dict[str, Any]:
    _id(campaign_id, "campaign_id")
    if kind not in {"KEYWORDS", "CAMPAIGN_NEGATIVES", "AD_GROUP_NEGATIVES"}:
        raise validation_error("unsupported targeting kind", field_name="kind")
    filters: list[dict[str, Any]] = [{"field": "campaignId", "operator": "EQUALS", "value": int(campaign_id)}]
    if kind != "KEYWORDS":
        filters.append({"field": "adGroupId", "operator": "IS_NULL" if kind == "CAMPAIGN_NEGATIVES" else "IS_NOT_NULL"})
    return _result("keywords" if kind == "KEYWORDS" else "negative_keywords", ad_account_id,
                   {"filters": filters, "pagination": _page(offset, page_size)},
                   note="Current targeting for the specified campaign; no app or market identity is inferred and no changes are made.")


def target_cpa_suggestion(*, ad_account_id: str, adam_id: str, country: str) -> dict[str, Any]:
    _id(adam_id, "adam_id")
    _market(country)
    body = {"filters": [{"field": "promotedObjectId", "operator": "EQUALS", "value": [adam_id]},
                        {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]},
                        {"field": "countryOrRegion", "operator": "IN", "value": [country]}]}
    result = _query("target_cpa_suggestion", ad_account_id, body)["result"]
    if result is not None and (not isinstance(result, dict) or str(result.get("promotedObjectId")) != adam_id or
            not isinstance(result.get("countryOrRegion"), list) or result["countryOrRegion"] != [country]):
        raise asc_state_error("Apple Ads returned a target CPA outside the requested scope", code="ADS_MALFORMED_RESPONSE")
    return {"source": "apple_ads_platform_api_v1", "ad_account_id": ad_account_id, "adam_id": adam_id,
            "country": country, "suggestion": result, "status": "available" if result is not None else "empty",
            "note": "Apple's suggested target CPA for a new campaign is based on qualifying historical tap-install CPI; no campaign is changed."}


def search_term_report(*, ad_account_id: str, campaign_id: str, start: str, end: str,
                       ad_group_id: str | None = None, group_by_country: bool = False,
                       offset: int = 0, page_size: int = 100) -> dict[str, Any]:
    _id(campaign_id, "campaign_id")
    if ad_group_id is not None:
        _id(ad_group_id, "ad_group_id")
    first, last = _period(start, end)
    if (last - first).days >= 90:
        raise validation_error("daily search-term report range cannot exceed 90 days", field_name="end")
    filters = [{"field": "campaignId", "operator": "EQUALS", "value": campaign_id}]
    if ad_group_id is not None:
        filters.append({"field": "adGroupId", "operator": "EQUALS", "value": ad_group_id})
    time_range = {"start": start, "end": end, "timeZone": "ORTZ"}
    if first != last:
        time_range["granularity"] = "DAILY"
    body: dict[str, Any] = {"filters": filters, "timeRange": time_range, "pagination": _page(offset, page_size)}
    if group_by_country:
        body["groupBy"] = ["countryOrRegion"]
    return _result("search_terms", ad_account_id, body,
                   note="Paid search-term report is scoped to the supplied campaign, not verified against an app. "
                        "Apple may suppress low-volume terms; ORTZ is the ad account reporting timezone.")

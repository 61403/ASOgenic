from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError, asc_state_error
from asogenic.models.metadata import ASCLocalizationData
from asogenic.tools import apple_ads, search_analysis


@pytest.fixture(autouse=True)
def reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def page(rows, next_offset=None):
    return {"rows": rows, "pagination": {"next_offset": next_offset}}


def setup(monkeypatch):
    client = Mock()
    client.resolve_app.return_value = SimpleNamespace(app_id="789", app_info_id="info", version_id="version")
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData("en-US", "info-loc", "version-loc",
        name="Task Planner", subtitle="Better daily work", keywords="calendar,organizer")}
    context.set_asc_client(client)
    monkeypatch.setattr(apple_ads, "popularity", lambda **kwargs: page([
        {"searchTerm": "task planner", "searchPopularity1to100": 70, "rankInGenre": 3}]))
    monkeypatch.setattr(apple_ads, "suggestions", lambda **kwargs: page([
        {"text": "Task Planner", "popularity": 4}, {"text": "habit tracker", "popularity": 2}]))
    monkeypatch.setattr(apple_ads, "phrase_suggestions", lambda **kwargs: page([
        {"phrase": "task planner", "popularity": 77}]))
    monkeypatch.setattr(apple_ads, "impression_share", lambda **kwargs: page([
        {"searchTerm": "task planner", "day": "2026-11-28", "lowImpressionShare": 0.91, "highImpressionShare": 1.0},
        {"searchTerm": None, "lowImpressionShare": 0.1}]))
    monkeypatch.setattr(apple_ads, "app_eligibility", lambda **kwargs: page([
        {"adamId": 789, "countryOrRegion": "US", "state": "ELIGIBLE", "deviceClass": "IPHONE"}]))
    monkeypatch.setattr(apple_ads, "target_cpa_suggestion", lambda **kwargs: {"status": "available",
        "suggestion": {"promotedObjectId": "789", "countryOrRegion": ["US"],
                       "suggestedTargetCPA": {"amount": "1.50", "currency": "USD"}}})
    monkeypatch.setattr(apple_ads, "campaign_targeting", lambda **kwargs: page([
        {"campaignId": 456, "adAccountId": 123, "text": "task planner", "kind": kwargs["kind"]}]))
    monkeypatch.setattr(apple_ads, "recommendations", lambda **kwargs: page([
        {"id": kwargs["recommendation_type"], "state": "AVAILABLE"}]))
    monkeypatch.setattr(apple_ads, "campaign", lambda **kwargs: {"campaign_id": kwargs["campaign_id"],
        "promoted_object_id": "789", "promoted_object_type": "APPSTORE_APP"})
    monkeypatch.setattr(apple_ads, "search_term_report", lambda **kwargs: page([
        {"metadata": {"countryOrRegion": "US", "searchTermText": "task planner"},
         "totalMetrics": {"taps": 7, "localSpend": {"amount": "1.25", "currency": "USD"}}},
        {"metadata": {"countryOrRegion": "GB", "searchTermText": "foreign"}},
        {"metadata": {"searchTermText": "unknown"}}]))
    return client


def run(**changes):
    args = {"app_id": "com.example.app", "platform": "IOS", "locale": "en-US", "ad_account_id": "123",
            "country": "US", "genre": "PRODUCTIVITY_UTILITIES", "popularity_start": "2026-11-22",
            "popularity_end": "2026-11-28", "performance_start": "2026-11-01", "performance_end": "2026-11-28",
            "seeds": ["task planning"], "campaign_ids": ["456"]}
    return search_analysis.search_evidence_report(**{**args, **changes})


def test_report_joins_source_scopes_without_merging_or_inventing_metrics(monkeypatch):
    client = setup(monkeypatch)
    result = run()
    terms = {row["term"].casefold(): row for row in result["terms"]}
    task = terms["task planner"]
    assert task["metadata_coverage"]["literal_matches"] == ["name"]
    assert {obs["source"] for obs in task["observations"]} == {
        "apple_ads_search_term_popularity", "apple_ads_keyword_suggestions", "apple_ads_phrase_suggestions",
        "apple_ads_paid_impression_share", "apple_ads_paid_search_terms", "apple_ads_targeting_keywords",
        "apple_ads_targeting_campaign_negatives", "apple_ads_targeting_ad_group_negatives"}
    popularity = next(obs for obs in task["observations"] if obs["source"] == "apple_ads_search_term_popularity")
    assert popularity["data"]["searchPopularity1to100"] == 70 and popularity["scope"]["genre"] == "PRODUCTIVITY_UTILITIES"
    paid = next(obs for obs in task["observations"] if obs["source"] == "apple_ads_paid_search_terms")
    assert paid["scope"]["timezone"] == "ORTZ" and paid["data"]["totalMetrics"]["localSpend"]["currency"] == "USD"
    assert result["unattributed_rows"] == {"apple_ads_paid_impression_share": 1, "campaign_other_country": 1, "campaign_country_missing": 1}
    assert "foreign" not in terms and "unknown" not in terms
    assert result["recommendations"]["DAILY_BUDGET"][0]["state"] == "AVAILABLE"
    assert result["eligibility"][0]["state"] == "ELIGIBLE"
    assert result["target_cpa_suggestion"]["suggestedTargetCPA"]["currency"] == "USD"
    assert result["sources"]["campaign_search_terms"]["456"]["status"] == "partial"
    assert result["sources"]["campaign_search_terms"]["456"]["error_code"] == "CAMPAIGN_COUNTRY_UNVERIFIED"
    assert "not zero" in result["note"]
    client.create_resource.assert_not_called()
    client.update_resource.assert_not_called()


def test_unavailable_partial_and_empty_sources_are_distinct(monkeypatch):
    setup(monkeypatch)
    monkeypatch.setattr(apple_ads, "suggestions", lambda **kwargs: (_ for _ in ()).throw(asc_state_error("down", code="ADS_DOWN")))
    monkeypatch.setattr(apple_ads, "impression_share", lambda **kwargs: page([]))
    def popularity(**kwargs):
        if kwargs["offset"] == 0:
            return page([{"searchTerm": "term", "searchPopularity1to100": 15}], next_offset=1)
        raise asc_state_error("page failed", code="ADS_DOWN")
    monkeypatch.setattr(apple_ads, "popularity", popularity)
    report = run(campaign_ids=[])
    assert report["sources"]["suggestions"]["status"] == "unavailable"
    assert report["sources"]["impression_share"]["status"] == "empty"
    assert report["sources"]["popularity"]["status"] == "partial"
    assert report["sources"]["popularity"]["next_offset"] == 1
    assert any(row["term"] == "term" for row in report["terms"])


def test_ads_empty_page_with_remaining_total_preserves_partial_results(monkeypatch):
    def query(kind, account, body):
        offset = body["pagination"]["offset"]
        rows = [{"countryOrRegion": "US", "genre": "PRODUCTIVITY_UTILITIES", "searchTerm": "planner"}] if offset == 0 else []
        return {"result": {"rows": rows}, "pagination": {"totalCount": 2}}

    monkeypatch.setattr(apple_ads, "_query", query)
    result = search_analysis._collect(lambda offset: apple_ads.popularity(ad_account_id="123", country="US",
        genre="PRODUCTIVITY_UTILITIES", start="2026-11-22", end="2026-11-28", offset=offset))
    assert result["status"] == "partial"
    assert result["complete"] is False
    assert result["error_code"] == "ADS_MALFORMED_RESPONSE"
    assert result["rows"][0]["searchTerm"] == "planner"


def test_foreign_campaign_is_not_read_and_missing_metadata_is_unknown(monkeypatch):
    client = setup(monkeypatch)
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData("en-US", None, "version-loc", keywords="calendar")}
    monkeypatch.setattr(apple_ads, "campaign", lambda **kwargs: {"promoted_object_id": "other", "promoted_object_type": "APPSTORE_APP"})
    search = Mock(side_effect=AssertionError("unrelated campaign must not be queried"))
    monkeypatch.setattr(apple_ads, "search_term_report", search)
    targeting = Mock(side_effect=AssertionError("unrelated campaign must not be queried"))
    monkeypatch.setattr(apple_ads, "campaign_targeting", targeting)
    report = run()
    assert report["sources"]["campaign_search_terms"]["456"]["error_code"] == "CAMPAIGN_APP_MISMATCH"
    assert next(row for row in report["terms"] if row["term"] == "habit tracker")["metadata_coverage"]["status"] == "unknown"
    search.assert_not_called()
    targeting.assert_not_called()


def test_pagination_limit_is_explicit_and_invalid_dates_fail_before_network(monkeypatch):
    client = setup(monkeypatch)
    monkeypatch.setattr(apple_ads, "popularity", lambda **kwargs: page([{"searchTerm": f"term-{kwargs['offset']}"}], kwargs["offset"] + 1))
    report = run(campaign_ids=[])
    assert report["sources"]["popularity"]["status"] == "partial"
    assert report["sources"]["popularity"]["error_code"] == "PAGE_LIMIT"
    client.resolve_app.reset_mock()
    with pytest.raises(ASOgenicError, match="Sunday-through-Saturday"):
        run(popularity_start="2026-11-23")
    client.resolve_app.assert_not_called()


def test_report_composes_real_ads_http_requests_and_verifies_campaign(monkeypatch):
    import json

    import httpx

    setup(monkeypatch)
    # Restore the actual module functions that setup replaced, while retaining the ASC client mock.
    import importlib
    importlib.reload(apple_ads)
    monkeypatch.setenv("ASOGENIC_APPLE_ADS_ACCESS_TOKEN", "test-token")
    real_client = httpx.Client
    seen = []
    def handler(request):
        seen.append((request.method, request.url.path))
        assert request.headers["authorization"] == "Bearer test-token"
        assert request.headers["x-ap-context"] == "adAccountId=123;"
        if request.url.path == "/v1/campaigns/456":
            body = {"result": {"id": 456, "adAccountId": 123, "promotedObjectId": "789", "promotedObjectType": "APPSTORE_APP"}}
        elif request.url.path == "/v1/insights/apps/search-term-popularity/query":
            body = {"result": {"rows": [{"countryOrRegion": "US", "genre": "PRODUCTIVITY_UTILITIES", "searchTerm": "task planner"}]},
                    "pagination": {"totalCount": 1}}
        elif request.url.path == "/v1/suggestions/keywords/query":
            body = {"result": [{"text": "task planner", "popularity": 4}], "pagination": {"totalCount": 1}}
        elif request.url.path == "/v1/suggestions/phrases/query":
            body = {"result": [{"phrase": "task planner", "popularity": 77}], "pagination": {"totalCount": 1}}
        elif request.url.path == "/v1/insights/apps/impression-share/query":
            body = {"result": {"rows": []}, "pagination": {"totalCount": 0}}
        elif request.url.path == "/v1/eligibilities/apps/query":
            body = {"result": [{"adamId": 789, "countryOrRegion": "US", "state": "ELIGIBLE"}],
                    "pagination": {"totalCount": 1}}
        elif request.url.path == "/v1/suggestions/target-cpas/query":
            body = {"result": {"promotedObjectId": "789", "countryOrRegion": ["US"],
                               "suggestedTargetCPA": {"amount": "1.50", "currency": "USD"}}, "pagination": None}
        elif request.url.path in {"/v1/keywords/query", "/v1/negative-keywords/query"} or request.url.path.startswith("/v1/recommendations/"):
            body = {"result": [], "pagination": {"totalCount": 0}}
        else:
            assert request.url.path == "/v1/reports/apps/searchterms/query"
            assert json.loads(request.content)["groupBy"] == ["countryOrRegion"]
            body = {"result": {"rows": [{"metadata": {"campaignId": 456, "adAccountId": 123,
                "countryOrRegion": "US", "searchTermText": "task planner"}, "totalMetrics": {"taps": 1}}]},
                    "pagination": {"totalCount": 1}}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(body).encode()))
    monkeypatch.setattr(apple_ads.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    report = run()
    assert report["sources"]["campaign_search_terms"]["456"]["status"] == "available"
    assert ("GET", "/v1/campaigns/456") in seen
    assert ("POST", "/v1/reports/apps/searchterms/query") in seen
    assert len(report["terms"][0]["observations"]) == 4


def test_targeting_and_cpa_failures_do_not_imply_empty_or_block_other_sources(monkeypatch):
    setup(monkeypatch)
    monkeypatch.setattr(apple_ads, "target_cpa_suggestion", lambda **kwargs: (_ for _ in ()).throw(
        asc_state_error("unavailable", code="ADS_DOWN")))
    def targeting(**kwargs):
        if kwargs["kind"] == "KEYWORDS":
            if kwargs["offset"] == 0:
                return page([{"text": "existing target"}], next_offset=1)
            raise asc_state_error("page failed", code="ADS_DOWN")
        if kwargs["kind"] == "CAMPAIGN_NEGATIVES":
            raise asc_state_error("not authorized", code="ADS_FORBIDDEN")
        return page([])
    monkeypatch.setattr(apple_ads, "campaign_targeting", targeting)
    report = run()
    target = report["sources"]["campaign_targeting"]["456"]
    assert target["KEYWORDS"]["status"] == "partial"
    assert target["CAMPAIGN_NEGATIVES"]["status"] == "unavailable"
    assert target["AD_GROUP_NEGATIVES"]["status"] == "empty"
    assert report["sources"]["target_cpa_suggestion"]["status"] == "unavailable"
    assert report["target_cpa_suggestion"] is None
    assert any(row["term"] == "existing target" for row in report["terms"])
    assert report["sources"]["eligibility"]["status"] == "available"


def test_report_includes_gated_advisories_and_never_modifies_apple(monkeypatch):
    client = setup(monkeypatch)
    monkeypatch.setattr(apple_ads, "campaign_targeting", lambda **kwargs: page([]))
    monkeypatch.setattr(apple_ads, "search_term_report", lambda **kwargs: page([
        {"metadata": {"countryOrRegion": "US", "searchTermText": "habit tracker", "adGroupId": 42,
                      "keyword": {"matchType": "BROAD"}}, "totalMetrics": {"taps": 12, "totalInstalls": 2}}]))
    report = run()
    actions = [finding for finding in report["advisory_findings"] if finding["term"] == "habit tracker"]
    assert {finding["kind"] for finding in actions} == {"metadata_candidate", "review_exact_target"}
    assert next(f for f in actions if f["kind"] == "review_exact_target")["ad_group_id"] == 42
    client.create_resource.assert_not_called()
    client.update_resource.assert_not_called()

import json

import httpx
import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import apple_ads

_HTTP_CLIENT = httpx.Client


@pytest.fixture(autouse=True)
def runtime(monkeypatch):
    context.configure_runtime(context.LocalRuntime())
    monkeypatch.setenv("ASOGENIC_APPLE_ADS_ACCESS_TOKEN", "test.secret-token")
    yield
    context.configure_runtime(context.LocalRuntime())


def attach_transport(monkeypatch, handler):
    monkeypatch.setattr(apple_ads.httpx, "Client", lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(handler), **kwargs))


def response(status, payload, headers=None):
    return httpx.Response(status, stream=httpx.ByteStream(json.dumps(payload).encode()), headers=headers)


def popularity(**kwargs):
    args = {"ad_account_id": "123", "country": "US", "genre": "PRODUCTIVITY_UTILITIES",
            "start": "2026-11-22", "end": "2026-11-28"}
    return apple_ads.popularity(**{**args, **kwargs})


def test_popularity_request_auth_scope_and_pagination(monkeypatch):
    def handler(request):
        assert str(request.url) == "https://api.ads.apple.com/v1/insights/apps/search-term-popularity/query"
        assert request.headers["authorization"] == "Bearer test.secret-token"
        assert request.headers["x-ap-context"] == "adAccountId=123;"
        body = json.loads(request.content)
        assert body["timeRange"] == {"start": "2026-11-22", "end": "2026-11-28", "granularity": "WEEKLY_SUN_SAT"}
        assert body["fields"] == ["rankInGenre", "searchPopularityInGenre", "searchPopularity1to100", "searchPopularity1to5"]
        return response(200, {"result": {"rows": [{"countryOrRegion": "US", "genre": "PRODUCTIVITY_UTILITIES",
                                                    "searchTerm": "planner", "searchPopularity1to100": 75}]},
                              "pagination": {"totalCount": 2}})
    attach_transport(monkeypatch, handler)
    result = popularity(page_size=1)
    assert result["source"] == "apple_ads_platform_api_v1"
    assert result["pagination"]["next_offset"] == 1
    assert "test.secret-token" not in str(result)
    assert "distinct" in result["note"]


def test_impression_share_and_suggestions_request_shapes(monkeypatch):
    def handler(request):
        body = json.loads(request.content)
        if "impression-share" in str(request.url):
            assert body["filters"][0] == {"field": "promotedObjectId", "operator": "IN", "value": ["456"]}
            assert body["options"]["impressionShareReportType"] == "FIRST_SLOT"
            return response(200, {"result": {"rows": [{"promotedObjectId": "456", "countryOrRegion": "US",
                "lowImpressionShare": 0.91, "highImpressionShare": 1.0}]}, "pagination": {"totalCount": 1}})
        assert request.url.path == "/v1/suggestions/keywords/query"
        assert body["filters"][-1] == {"field": "terms", "operator": "IN", "value": ["plan"]}
        return response(200, {"result": [{"text": "planner", "popularity": 80}]})
    attach_transport(monkeypatch, handler)
    result = apple_ads.impression_share(ad_account_id="123", adam_id="456", country="US", start="2026-11-01",
                                       end="2026-11-30", report_type="FIRST_SLOT")
    assert result["rows"][0]["highImpressionShare"] == 1.0
    assert result["pagination"]["next_offset"] is None
    suggestions = apple_ads.suggestions(ad_account_id="123", adam_id="456", country="US", terms=["plan"])
    assert suggestions["rows"][0]["text"] == "planner"
    assert suggestions["pagination"]["next_offset"] == 1  # Unknown total: caller can check another page.


def test_phrase_suggestions_are_app_scoped_not_market_scoped(monkeypatch):
    def handler(request):
        assert request.url.path == "/v1/suggestions/phrases/query"
        assert json.loads(request.content)["filters"] == [
            {"field": "promotedObjectId", "operator": "EQUALS", "value": ["456"]},
            {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]},
            {"field": "queryType", "operator": "EQUALS", "value": ["SUGGESTION"]}]
        return response(200, {"result": [{"phrase": "task manager", "popularity": 80}], "pagination": {"totalCount": 1}})
    attach_transport(monkeypatch, handler)
    result = apple_ads.phrase_suggestions(ad_account_id="123", adam_id="456")
    assert result["rows"][0]["phrase"] == "task manager"
    assert "do not identify a storefront" in result["note"]


def test_rejects_cross_scope_and_malformed_pagination(monkeypatch):
    attach_transport(monkeypatch, lambda request: response(200, {"result": {"rows": [
        {"countryOrRegion": "GB", "genre": "PRODUCTIVITY_UTILITIES"}]}, "pagination": {"totalCount": 1}}))
    with pytest.raises(ASOgenicError, match="outside the requested country"):
        popularity()
    attach_transport(monkeypatch, lambda request: response(200, {"result": {"rows": [{}]}, "pagination": {"totalCount": 0}}))
    with pytest.raises(ASOgenicError, match="inconsistent pagination"):
        popularity()


def test_empty_page_before_advertised_total_is_not_complete(monkeypatch):
    attach_transport(monkeypatch, lambda request: response(200, {"result": {"rows": []},
                                                                "pagination": {"totalCount": 2}}))
    with pytest.raises(ASOgenicError, match="inconsistent pagination"):
        popularity(offset=1)
    assert popularity(offset=2)["pagination"]["next_offset"] is None


def test_hosted_never_uses_process_ads_token(monkeypatch):
    class Hosted(context.LocalRuntime):
        @property
        def allows_local_files(self):
            return False
    context.configure_runtime(Hosted())
    attach_transport(monkeypatch, lambda request: pytest.fail("must not send a request"))
    with pytest.raises(ASOgenicError, match="not configured for this account"):
        popularity()


def test_auth_redirect_size_and_encoding_errors(monkeypatch):
    for status, expected in [(401, "permissions"), (302, "query failed")]:
        attach_transport(monkeypatch, lambda request, status=status: response(status, {}))
        with pytest.raises(ASOgenicError, match=expected) as exc:
            popularity()
        assert "test.secret-token" not in str(exc.value)
        if status == 401:
            assert exc.value.detail["provider"] == "apple_ads"
            assert "requested ad account" in str(exc.value)
    attach_transport(monkeypatch, lambda request: response(200, {}, headers={"content-encoding": "gzip"}))
    with pytest.raises(ASOgenicError, match="unsupported content encoding"):
        popularity()
    monkeypatch.setattr(apple_ads, "_MAX_RESPONSE", 10)
    attach_transport(monkeypatch, lambda request: response(200, {"result": {"rows": []}}))
    with pytest.raises(ASOgenicError) as exc:
        popularity()
    assert exc.value.code == "ADS_RESPONSE_TOO_LARGE"


def test_bad_input_rejected_before_network(monkeypatch):
    attach_transport(monkeypatch, lambda request: pytest.fail("must not send a request"))
    for values in ({"country": "us"}, {"genre": "UNKNOWN"}, {"start": "2026-11-23"},
                   {"ad_account_id": "../123"}, {"page_size": 0}):
        with pytest.raises(ASOgenicError):
            popularity(**values)
    with pytest.raises(ASOgenicError, match="30 days"):
        apple_ads.impression_share(ad_account_id="123", adam_id="456", country="US", start="2026-10-01", end="2026-11-01")


@pytest.mark.parametrize("kind,path", [("DAILY_BUDGET", "daily-budgets"), ("TARGET_CPA", "target-cpas")])
def test_recommendations_are_app_scoped_and_read_only(monkeypatch, kind, path):
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == f"/v1/recommendations/{path}/query"
        body = json.loads(request.content)
        assert body["filters"] == [{"field": "promotedObjectId", "operator": "EQUALS", "value": ["456"]},
                                   {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]},
                                   {"field": "state", "operator": "EQUALS", "value": ["AVAILABLE"]}]
        return response(200, {"result": [{"promotedObjectId": "456", "promotedObjectType": "APPSTORE_APP",
                                         "state": "AVAILABLE", "id": "one"}], "pagination": {"totalCount": 1}})
    attach_transport(monkeypatch, handler)
    result = apple_ads.recommendations(ad_account_id="123", adam_id="456", recommendation_type=kind)
    assert result["rows"][0]["id"] == "one"
    assert "does not apply or dismiss" in result["note"]


def test_recommendations_reject_cross_app_results(monkeypatch):
    attach_transport(monkeypatch, lambda request: response(200, {"result": [
        {"promotedObjectId": "999", "promotedObjectType": "APPSTORE_APP"}]}))
    with pytest.raises(ASOgenicError, match="outside the requested app"):
        apple_ads.recommendations(ad_account_id="123", adam_id="456", recommendation_type="DAILY_BUDGET")


def test_search_term_report_scopes_campaign_and_account(monkeypatch):
    def handler(request):
        assert request.url.path == "/v1/reports/apps/searchterms/query"
        body = json.loads(request.content)
        assert body["filters"] == [{"field": "campaignId", "operator": "EQUALS", "value": "456"},
                                   {"field": "adGroupId", "operator": "EQUALS", "value": "789"}]
        assert body["timeRange"] == {"start": "2026-11-01", "end": "2026-11-30", "timeZone": "ORTZ", "granularity": "DAILY"}
        assert body["groupBy"] == ["countryOrRegion"]
        return response(200, {"result": {"rows": [{"metadata": {"campaignId": 456, "adAccountId": 123, "adGroupId": 789},
                                                      "totalMetrics": {"taps": 42}}]}, "pagination": {"totalCount": 1}})
    attach_transport(monkeypatch, handler)
    result = apple_ads.search_term_report(ad_account_id="123", campaign_id="456", ad_group_id="789",
        start="2026-11-01", end="2026-11-30", group_by_country=True)
    assert result["rows"][0]["totalMetrics"]["taps"] == 42
    assert "not verified against an app" in result["note"]


def test_search_term_report_single_day_and_cross_campaign_rejection(monkeypatch):
    def handler(request):
        assert "granularity" not in json.loads(request.content)["timeRange"]
        return response(200, {"result": {"rows": [{"metadata": {"campaignId": 999, "adAccountId": 123}}]}})
    attach_transport(monkeypatch, handler)
    with pytest.raises(ASOgenicError, match="outside the requested campaign"):
        apple_ads.search_term_report(ad_account_id="123", campaign_id="456", start="2026-11-01", end="2026-11-01")


def test_campaign_lookup_checks_account_and_identity(monkeypatch):
    def handler(request):
        assert request.method == "GET" and request.url.path == "/v1/campaigns/456"
        assert request.headers["x-ap-context"] == "adAccountId=123;"
        return response(200, {"result": {"id": 456, "adAccountId": 123, "promotedObjectId": "789",
                                          "promotedObjectType": "APPSTORE_APP", "status": "ENABLED"}})
    attach_transport(monkeypatch, handler)
    campaign = apple_ads.campaign(ad_account_id="123", campaign_id="456")
    assert campaign["promoted_object_id"] == "789"
    attach_transport(monkeypatch, lambda request: response(200, {"result": {"id": 456, "adAccountId": 999,
        "promotedObjectId": "789", "promotedObjectType": "APPSTORE_APP"}}))
    with pytest.raises(ASOgenicError, match="unrelated campaign"):
        apple_ads.campaign(ad_account_id="123", campaign_id="456")


@pytest.mark.parametrize("kind,path,level", [
    ("KEYWORDS", "/v1/keywords/query", None),
    ("CAMPAIGN_NEGATIVES", "/v1/negative-keywords/query", "IS_NULL"),
    ("AD_GROUP_NEGATIVES", "/v1/negative-keywords/query", "IS_NOT_NULL"),
])
def test_targeting_queries_verify_campaign_account_and_level(monkeypatch, kind, path, level):
    def handler(request):
        assert request.url.path == path
        filters = json.loads(request.content)["filters"]
        assert filters[0] == {"field": "campaignId", "operator": "EQUALS", "value": 456}
        if level:
            assert filters[1] == {"field": "adGroupId", "operator": level}
        row = {"campaignId": 456, "adAccountId": 123, "adGroupId": None if level == "IS_NULL" else 999,
               "text": "planner", "status": "ENABLED"}
        return response(200, {"result": [row], "pagination": {"totalCount": 1}})
    attach_transport(monkeypatch, handler)
    result = apple_ads.campaign_targeting(ad_account_id="123", campaign_id="456", kind=kind)
    assert result["rows"][0]["text"] == "planner"


def test_targeting_refuses_wrong_parent_or_negative_level(monkeypatch):
    for row in ({"campaignId": 111, "adAccountId": 123, "adGroupId": None},
                {"campaignId": 456, "adAccountId": 999, "adGroupId": None},
                {"campaignId": 456, "adAccountId": 123, "adGroupId": 1}):
        attach_transport(monkeypatch, lambda request, row=row: response(200, {"result": [row], "pagination": {"totalCount": 1}}))
        with pytest.raises(ASOgenicError):
            apple_ads.campaign_targeting(ad_account_id="123", campaign_id="456", kind="CAMPAIGN_NEGATIVES")


def test_campaign_negative_accepts_documented_omitted_ad_group(monkeypatch):
    attach_transport(monkeypatch, lambda request: response(200, {"result": [
        {"campaignId": 456, "adAccountId": 123, "text": "free", "matchType": "EXACT"}],
        "pagination": {"totalCount": 1}}))
    assert apple_ads.campaign_targeting(ad_account_id="123", campaign_id="456",
                                        kind="CAMPAIGN_NEGATIVES")["rows"][0]["text"] == "free"
    with pytest.raises(ASOgenicError):
        apple_ads.campaign_targeting(ad_account_id="123", campaign_id="456", kind="AD_GROUP_NEGATIVES")


def test_eligibility_checks_response_app_and_market(monkeypatch):
    def handler(request):
        assert request.url.path == "/v1/eligibilities/apps/query"
        assert json.loads(request.content)["filters"] == [
            {"field": "adamId", "operator": "EQUALS", "value": 456},
            {"field": "countryOrRegion", "operator": "EQUALS", "value": "US"}]
        return response(200, {"result": [{"adamId": 456, "countryOrRegion": "US", "state": "ELIGIBLE"}],
                              "pagination": {"totalCount": 1}})
    attach_transport(monkeypatch, handler)
    assert apple_ads.app_eligibility(ad_account_id="123", adam_id="456", country="US")["rows"][0]["state"] == "ELIGIBLE"
    attach_transport(monkeypatch, lambda request: response(200, {"result": [{"adamId": 456, "countryOrRegion": "GB"}],
                                                                 "pagination": {"totalCount": 1}}))
    with pytest.raises(ASOgenicError, match="outside the requested scope"):
        apple_ads.app_eligibility(ad_account_id="123", adam_id="456", country="US")


def test_target_cpa_single_result_preserves_scope_and_currency(monkeypatch):
    def handler(request):
        assert request.url.path == "/v1/suggestions/target-cpas/query"
        body = json.loads(request.content)
        assert "pagination" not in body
        assert body["filters"][-1] == {"field": "countryOrRegion", "operator": "IN", "value": ["US"]}
        return response(200, {"result": {"promotedObjectId": "456", "countryOrRegion": ["US"],
                                         "suggestedTargetCPA": {"amount": "1.50", "currency": "USD"}}})
    attach_transport(monkeypatch, handler)
    result = apple_ads.target_cpa_suggestion(ad_account_id="123", adam_id="456", country="US")
    assert result["status"] == "available"
    assert result["suggestion"]["suggestedTargetCPA"]["currency"] == "USD"
    attach_transport(monkeypatch, lambda request: response(200, {"result": {"promotedObjectId": "456", "countryOrRegion": ["GB"]}}))
    with pytest.raises(ASOgenicError, match="outside the requested scope"):
        apple_ads.target_cpa_suggestion(ad_account_id="123", adam_id="456", country="US")
    attach_transport(monkeypatch, lambda request: response(200, {"result": None}))
    assert apple_ads.target_cpa_suggestion(ad_account_id="123", adam_id="456", country="US")["status"] == "empty"


def test_provider_error_envelope_cannot_be_mistaken_for_empty_cpa(monkeypatch):
    attach_transport(monkeypatch, lambda request: response(200, {"result": None,
        "error": {"message": "private provider detail"}}))
    with pytest.raises(ASOgenicError) as exc:
        apple_ads.target_cpa_suggestion(ad_account_id="123", adam_id="456", country="US")
    assert exc.value.code == "ADS_PROVIDER_ERROR"
    assert "private provider detail" not in str(exc.value)

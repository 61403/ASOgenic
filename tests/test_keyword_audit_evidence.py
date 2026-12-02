from unittest.mock import Mock

import pytest

from asogenic import context, pool_signing
from asogenic.aso.keyword_audit import audit_keywords
from asogenic.aso.keyword_evidence import evidence_report
from asogenic.errors import ASOgenicError
from asogenic.models.metadata import ASCLocalizationData
from asogenic.tools.keyword_audit import audit_live_keywords


def test_keyword_audit_checks_bytes_duplicates_overlap_blocked_and_cross_locale():
    result = audit_keywords([
        {"locale": "en-US", "name": "Café Tracker", "subtitle": "Sleep Better",
         "keywords": "cafe,Health,health,sleep aid,tracker,,競合"},
        {"locale": "fr-FR", "name": "Autre", "keywords": "health,sommeil"},
    ], blocked_terms=["競合", "sleep aid", "hea"])
    us, france = result["locales"]
    assert us["bytes_used"] == len(us["keywords"].encode("utf-8"))
    assert us["duplicate_phrases"] == ["health"]
    assert us["repeated_tokens"] == ["health"]
    assert us["overlap_with_name"] == ["cafe", "tracker"]
    assert us["overlap_with_subtitle"] == ["sleep"]
    assert us["empty_entries"] == 1
    assert us["blocked_matches"] == [{"term": "競合", "fields": ["keywords"]},
                                     {"term": "sleep aid", "fields": ["keywords"]}]
    assert france["blocked_matches"] == []
    assert result["repeated_across_locales"] == [{"phrase": "health", "locales": ["en-US", "fr-FR"]}]
    assert result["repeated_tokens_across_locales"] == [{"token": "health", "locales": ["en-US", "fr-FR"]}]


def test_keyword_audit_handles_cjk_bytes_and_does_not_claim_substring_overlap():
    result = audit_keywords([{"locale": "ja", "name": "健康管理", "keywords": "健康,睡眠," + "界" * 32}])
    locale = result["locales"][0]
    assert locale["bytes_used"] == len(locale["keywords"].encode("utf-8"))
    assert locale["over_limit"]
    assert locale["overlap_with_name"] == []
    assert "does not establish Apple indexing" in result["note"]


def test_keyword_audit_rejects_duplicates_and_bad_blocklist():
    with pytest.raises(ASOgenicError):
        audit_keywords([{"locale": "en-US"}, {"locale": "EN-us"}])
    with pytest.raises(ASOgenicError):
        audit_keywords([{"locale": "en-US"}], blocked_terms=[","])


def test_live_audit_reads_current_state_without_seeding_session_or_writing():
    context.configure_runtime(context.LocalRuntime())
    context.reset_session_store()
    client = Mock()
    client.resolve_app.return_value = Mock(app_info_id="a", version_id="v")
    client.fetch_all_localizations.return_value = {"en-US": ASCLocalizationData(
        locale="en-US", app_info_localization_id="i", version_localization_id="v", name="Tracker", keywords="tracker")}
    context.set_asc_client(client)
    try:
        result = audit_live_keywords(app_id="test.bundle", platform="IOS", locale_ids=["en-US", "ja"])
        assert result["missing_locales"] == ["ja"]
        assert result["locales"][0]["overlap_with_name"] == ["tracker"]
        assert context.SESSION_STORE.get("test.bundle-IOS-v") is None
        client.update_app_info_localization.assert_not_called()
    finally:
        context.reset_asc_client()
        context.reset_session_store()


def _observation(**changes):
    return {"market": "US", "locale": "en-US", "source": "Apple Ads recommendations",
            "source_type": "apple_ads", "observed_date": "2026-12-02", "term": "sleep tracker",
            "seed": "sleep diary", "metric": "search_popularity", "value": 4, "scale": "1-5 ordinal",
            **changes}


def test_evidence_preserves_unverified_scales_metrics_and_market_separation():
    observations = [_observation(), _observation(market="DE", locale="de-DE", value=12.5,
                                                   metric="impressions", scale="count", source="Campaign report")]
    result = evidence_report(observations)
    assert [group["market"] for group in result["markets"]] == ["DE", "US"]
    assert result["markets"][0]["observations"][0] == observations[1]
    assert result["markets"][1]["observations"][0] == observations[0]
    assert result["source"] == "client_supplied_unverified"
    assert "not directly comparable" in result["note"]


@pytest.mark.parametrize("changes", [
    {"market": "us"}, {"observed_date": "yesterday"}, {"value": float("nan")},
    {"source_type": "invented"}, {"scale": ""}, {"value": True},
])
def test_evidence_rejects_malformed_observations(changes):
    with pytest.raises(ASOgenicError):
        evidence_report([_observation(**changes)])


def test_pool_signature_binds_research_provenance():
    pool = pool_signing.sign({"locale_id": "en-US", "terms": [], "research_provenance": {
        "market": "US", "popularity": {"source": "asogenic_estimate"}}})
    pool["research_provenance"]["market"] = "DE"
    with pytest.raises(ASOgenicError, match="signature"):
        pool_signing.verify(pool)


def test_evidence_compares_only_exact_market_locale_and_signed_pool():
    from asogenic.tools.keyword_evidence import prepare_keyword_evidence

    signed = pool_signing.sign({"locale_id": "en-US", "research_provenance": {
        "market": "US", "researched_at": "2026-12-01T00:00:00+00:00"},
        "terms": [{"term": "Sleep Tracker", "popularity": 70}]})
    rows = [_observation(), _observation(market="DE"), _observation(locale="en-GB")]
    result = prepare_keyword_evidence(observations=rows, pool=signed)
    comparison = result["pool_comparison"]["comparisons"]
    assert len(comparison) == 1
    assert comparison[0]["observation_value"] == 4
    assert comparison[0]["observation_scale"] == "1-5 ordinal"
    assert comparison[0]["asogenic_estimate"] == 70
    assert comparison[0]["estimate_scale"] == "0-100"
    signed["terms"][0]["popularity"] = 100
    with pytest.raises(ASOgenicError, match="signature"):
        prepare_keyword_evidence(observations=rows, pool=signed)

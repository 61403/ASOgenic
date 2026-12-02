from copy import deepcopy

from asogenic.tools.search_advice import candidate_findings
from asogenic.tools.search_analysis import _comparison


def inventory(rows, *, complete=True):
    return {"status": ("available" if rows else "empty") if complete else "partial", "complete": complete, "rows": rows}


def observation(term="habit tracker", installs=2, taps=20, match="BROAD"):
    return {"source": "apple_ads_paid_search_terms", "scope": {"campaign_id": "456", "country": "US",
        "start": "2026-11-01", "end": "2026-11-30"}, "data": {
        "metadata": {"searchTermText": term, "keyword": {"matchType": match}},
        "totalMetrics": {"taps": taps, "totalInstalls": installs}}}


def data(installs=2, taps=20):
    terms = [{"term": "habit tracker", "metadata_coverage": {"status": "no_literal_match"}, "observations": [
        observation(installs=installs, taps=taps), {"source": "apple_ads_keyword_suggestions", "data": {}, "scope": {}}]}]
    campaigns = {"456": {"status": "available", "complete": True}}
    targeting = {"456": {"KEYWORDS": inventory([{"text": "different", "matchType": "EXACT"}]),
                        "CAMPAIGN_NEGATIVES": inventory([]), "AD_GROUP_NEGATIVES": inventory([])}}
    return terms, campaigns, targeting


def findings(data):
    terms, campaigns, targeting = data
    return candidate_findings(terms=terms, campaigns=campaigns, targeting=targeting, normalise=_comparison)


def test_converting_broad_term_and_metadata_candidates_are_scoped():
    items = findings(data())
    assert [x["kind"] for x in items] == ["metadata_candidate", "review_exact_target"]
    assert items[1]["campaign_id"] == "456" and items[1]["country"] == "US"
    assert "other campaigns" in items[1]["note"]
    assert "unverified" in items[0]["note"]


def test_negative_candidate_is_advisory_and_requires_observed_zero_installs():
    items = findings(data(installs=0, taps=10))
    assert [x["kind"] for x in items] == ["metadata_candidate", "review_negative_candidate"]
    assert "suppressed" in items[1]["note"]
    assert [x["kind"] for x in findings(data(installs=0, taps=9))] == ["metadata_candidate"]
    assert [x["kind"] for x in findings(data(installs=None, taps=50))] == ["metadata_candidate"]


def test_missing_partial_malformed_or_matching_inventories_block_absence_claims():
    for kind in ("KEYWORDS", "CAMPAIGN_NEGATIVES", "AD_GROUP_NEGATIVES"):
        batch = data()
        batch[2]["456"][kind]["complete"] = False
        assert "review_exact_target" not in [x["kind"] for x in findings(batch)]
    for row in ({"text": "!!!", "matchType": "EXACT"}, {"text": "other"},
                {"text": "other", "matchType": []}, {"text": "habit tracker", "matchType": "EXACT"}):
        batch = data()
        batch[2]["456"]["KEYWORDS"]["rows"] = [row]
        assert "review_exact_target" not in [x["kind"] for x in findings(batch)]
    batch = data(installs=0)
    batch[2]["456"]["CAMPAIGN_NEGATIVES"] = inventory([{"text": "Habit Tracker"}])
    assert "review_negative_candidate" not in [x["kind"] for x in findings(batch)]


def test_negative_candidate_suppressed_for_partial_reports_and_other_install_rows():
    batch = data(installs=0)
    batch[1]["456"]["complete"] = False
    assert "review_negative_candidate" not in [x["kind"] for x in findings(batch)]
    batch = data(installs=0)
    batch[0][0]["observations"].append(observation(installs=1))
    assert "review_negative_candidate" not in [x["kind"] for x in findings(batch)]
    batch = data(installs=0)
    batch[0][0]["observations"].append(observation(installs=None))
    assert "review_negative_candidate" not in [x["kind"] for x in findings(batch)]


def test_no_metadata_claim_when_localization_incomplete_or_already_matches():
    for status in ("unknown", "matched"):
        batch = deepcopy(data())
        batch[0][0]["metadata_coverage"]["status"] = status
        assert "metadata_candidate" not in [x["kind"] for x in findings(batch)]

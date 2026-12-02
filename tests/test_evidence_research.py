from datetime import UTC, datetime

import httpx
import pytest

from asogenic.aso.evidence_research import EvidenceValidationError, research_from_evidence
from asogenic.aso.storefront_catalog import GroundingExpectation
from asogenic.models.keywords import KeywordSource


def _now():
    return datetime(2026, 11, 8, tzinfo=UTC)


def _app(track_id, name, bundle_id):
    return {
        "trackId": track_id,
        "trackName": name,
        "bundleId": bundle_id,
        "primaryGenreId": 6013,
        "primaryGenreName": "Health & Fitness",
        "userRatingCount": 1200,
        "averageUserRating": 4.7,
    }


@pytest.mark.asyncio
async def test_valid_evidence_builds_grounded_scored_pool_without_network_clients():
    evidence = {
        "hints": {
            "fitness": {"hints": [{"term": "fitness"}, {"term": "fitness tracker"}]},
        },
        "searches": {
            "fitness": {"resultCount": 1, "results": [_app(1, "Fitness Tracker", "com.other.fit")]},
            "fitness tracker": {"resultCount": 1, "results": [_app(1, "Fitness Tracker", "com.other.fit")]},
        },
        "lookups": {"com.ours.app": {"results": []}},
    }

    pool = await research_from_evidence(
        locale_id="en-US",
        seeds=["fitness"],
        target_genre_id=6013,
        bundle_id="com.ours.app",
        known_brand_names=[],
        evidence=evidence,
        date_provider=_now,
    )

    keyword = next(term for term in pool.terms if term.term == "fitness")
    assert pool.country_code == "US"
    assert pool.grounding is GroundingExpectation.FULL
    assert keyword.popularity > 0
    assert keyword.relevance is not None and keyword.relevance > 0
    assert KeywordSource.AUTOCOMPLETE in keyword.sources
    assert pool.category_name == "Health & Fitness"


@pytest.mark.asyncio
async def test_missing_queries_and_lookup_degrade_without_http_or_network_dependency(monkeypatch):
    def reject_http_client(*args, **kwargs):
        raise AssertionError("evidence research must not construct an HTTP client")

    monkeypatch.setattr(httpx, "AsyncClient", reject_http_client)
    pool = await research_from_evidence(
        locale_id="en-US",
        seeds=["fitness"],
        target_genre_id=None,
        bundle_id="com.ours.app",
        known_brand_names=[],
        evidence={"hints": {}, "searches": {}},
        date_provider=_now,
    )
    assert pool.terms == []
    assert pool.grounding is GroundingExpectation.NONE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence",
    [
        {"hints": {}, "searches": {}, "extra": {}},
        {"hints": [], "searches": {}},
        {"hints": {"fitness": {"hints": ["fitness"]}}, "searches": {}},
        {"hints": {}, "searches": {"fitness": {"results": [{"trackId": True}]}}},
        {"hints": {}, "searches": {"fitness": {"results": [{"trackId": "not-an-id"}]}}},
        {"hints": {}, "searches": {}, "lookups": {"com.app": {"results": [{"trackId": 1}, {"trackId": 2}]}}},
    ],
)
async def test_malformed_evidence_is_rejected(evidence):
    with pytest.raises(EvidenceValidationError):
        await research_from_evidence(
            locale_id="en-US",
            seeds=["fitness"],
            target_genre_id=None,
            bundle_id="com.ours.app",
            known_brand_names=[],
            evidence=evidence,
            date_provider=_now,
        )


@pytest.mark.asyncio
async def test_evidence_payload_size_is_bounded():
    evidence = {"hints": {}, "searches": {"x": {"results": []}}, "lookups": {}}
    # Include JSON data that remains structurally valid but exceeds the global serialized cap.
    evidence["searches"]["x"]["results"].append({"trackId": 1, "description": "x" * 300_000})
    with pytest.raises(EvidenceValidationError):
        await research_from_evidence(
            locale_id="en-US",
            seeds=[],
            target_genre_id=None,
            bundle_id="com.ours.app",
            known_brand_names=[],
            evidence=evidence,
            date_provider=_now,
        )

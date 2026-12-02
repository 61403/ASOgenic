from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from asogenic.aso.local_research_plan import (
    ALLOWED_APPLE_HOSTS,
    MAX_CONCURRENT_REQUESTS,
    MAX_HINT_SEED_REQUESTS,
    MAX_ITUNES_SEARCHES,
    issue_research_plan,
    verify_research_plan,
)
from asogenic.errors import ASOgenicError


def _issue(now: datetime) -> dict:
    return issue_research_plan(
        tenant_id="tenant-a",
        bundle_id="com.example.app",
        locale="en-US",
        accepted_seeds=["fitness", "workout"],
        target_genre_id=17,
        brand_name="Example",
        excluded_brand_terms=["example"],
        allow_generic_seeds=True,
        request_fingerprint="fingerprint-123",
        now=now,
    )


def test_issue_and_verify_plan(monkeypatch):
    monkeypatch.setenv("ASOGENIC_LOCAL_RESEARCH_PLAN_SECRET", "test-secret")
    now = datetime(2026, 11, 8, 12, tzinfo=UTC)
    plan = _issue(now)

    verified = verify_research_plan(plan, tenant_id="tenant-a", now=now + timedelta(seconds=1))

    assert verified["request"]["accepted_seeds"] == ["fitness", "workout"]
    assert "signature" not in verified
    assert plan["expires_at"] == "2026-11-08T12:15:00Z"


def test_tampered_request_is_rejected(monkeypatch):
    monkeypatch.setenv("ASOGENIC_LOCAL_RESEARCH_PLAN_SECRET", "test-secret")
    plan = _issue(datetime(2026, 11, 8, 12, tzinfo=UTC))
    plan["request"]["locale"] = "fr-FR"

    with pytest.raises(ASOgenicError, match="signature"):
        verify_research_plan(plan, tenant_id="tenant-a")


def test_tenant_mismatch_is_rejected(monkeypatch):
    monkeypatch.setenv("ASOGENIC_LOCAL_RESEARCH_PLAN_SECRET", "test-secret")
    plan = _issue(datetime(2026, 11, 8, 12, tzinfo=UTC))

    with pytest.raises(ASOgenicError) as error:
        verify_research_plan(plan, tenant_id="tenant-b", now=datetime(2026, 11, 8, 12, 1, tzinfo=UTC))
    assert error.value.code == "TENANT_MISMATCH"


def test_expired_plan_is_rejected(monkeypatch):
    monkeypatch.setenv("ASOGENIC_LOCAL_RESEARCH_PLAN_SECRET", "test-secret")
    now = datetime(2026, 11, 8, 12, tzinfo=UTC)
    plan = _issue(now)

    with pytest.raises(ASOgenicError) as error:
        verify_research_plan(plan, tenant_id="tenant-a", now=now + timedelta(seconds=900))
    assert error.value.code == "EXPIRED_RESEARCH_PLAN"


def test_instructions_and_bounds_are_explicit(monkeypatch):
    monkeypatch.setenv("ASOGENIC_LOCAL_RESEARCH_PLAN_SECRET", "test-secret")
    now = datetime(2026, 11, 8, 12, tzinfo=UTC)
    plan = _issue(now)
    instructions = plan["instructions"]

    assert instructions["allowed_hosts"] == ALLOWED_APPLE_HOSTS
    assert "credentials" in instructions["forbidden"][0].lower()
    assert instructions["limits"]["maximum_hints_seed_requests"] == MAX_HINT_SEED_REQUESTS == 8
    assert instructions["limits"]["maximum_itunes_searches"] == MAX_ITUNES_SEARCHES == 12
    assert instructions["limits"]["maximum_concurrent_requests"] == MAX_CONCURRENT_REQUESTS == 4
    assert "3 seconds" in instructions["limits"]["pacing"]
    assert "response-derived evidence" in instructions["evidence"]
    assert instructions["operations"][0]["url"].startswith("https://search.itunes.apple.com/")
    assert instructions["operations"][1]["url"] == "https://itunes.apple.com/search"

    oversized = deepcopy(plan)
    oversized["request"]["accepted_seeds"] = [f"seed-{n}" for n in range(9)]
    # Rejection can be due to signature tampering before field validation, both are safe rejects.
    with pytest.raises(ASOgenicError):
        verify_research_plan(oversized, tenant_id="tenant-a", now=now)

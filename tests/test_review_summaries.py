from types import SimpleNamespace

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import reviews


class Client:
    def __init__(self):
        self.calls = []

    def find_app_by_bundle_id(self, bundle_id):
        assert bundle_id == "com.example.app"
        return SimpleNamespace(id="123")

    def list_resource(self, path, *, params):
        self.calls.append((path, params))
        return [
            {"type": "customerReviewSummarizations", "id": "first", "attributes": {
                "text": "Helpful", "platform": "IOS", "locale": "en-US", "createdDate": "2026-01-01"},
             "relationships": {"territory": {"data": {"type": "territories", "id": "USA"}}}},
            {"type": "customerReviewSummarizations", "id": "second", "attributes": {"text": "Other"}},
        ]


def test_review_summaries_preserve_apple_scope_and_unknown_territory(monkeypatch):
    client = Client()
    monkeypatch.setattr(context, "get_asc_client", lambda: client)
    result = reviews.list_review_summaries(app_id="com.example.app", platform="IOS")
    assert client.calls == [("/v1/apps/123/customerReviewSummarizations", {
        "filter[platform]": "IOS", "include": "territory"})]
    assert result["source"] == "apple_ai_generated_review_summaries"
    assert result["summaries"][0]["territory"] == "USA"
    assert result["summaries"][1]["territory"] is None


def test_review_summary_rejects_invalid_platform_without_network(monkeypatch):
    monkeypatch.setattr(context, "get_asc_client", lambda: pytest.fail("unexpected network"))
    with pytest.raises(ASOgenicError):
        reviews.list_review_summaries(app_id="com.example.app", platform="ANDROID")

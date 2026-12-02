from types import SimpleNamespace

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import testflight


@pytest.mark.parametrize("kind,resource", [("SCREENSHOT", "betaFeedbackScreenshotSubmissions"),
                                           ("CRASH", "betaFeedbackCrashSubmissions")])
def test_feedback_scoped_to_app_and_excludes_extra_fields(monkeypatch, kind, resource):
    class Client:
        def find_app_by_bundle_id(self, bundle_id):
            assert bundle_id == "com.example.app"
            return SimpleNamespace(id="123")

        def list_resource(self, path, *, params):
            assert path == f"/v1/apps/123/{resource}"
            assert "email" not in params[f"fields[{resource}]"]
            return [{"type": resource, "id": "submission", "attributes": {
                "comment": "A problem", "email": "private@example.com", "screenshots": ["secret"],
                "createdDate": "2026-01-01", "osVersion": "18"}}]

    monkeypatch.setattr(context, "get_asc_client", lambda: Client())
    result = testflight.list_beta_feedback(app_id="com.example.app", kind=kind)
    assert result["submissions"][0]["comment"] == "A problem"
    assert "email" not in result["submissions"][0]
    assert "screenshots" not in result["submissions"][0]
    assert result["kind"] == kind


def test_feedback_rejects_unknown_kind_before_network(monkeypatch):
    monkeypatch.setattr(context, "get_asc_client", lambda: pytest.fail("unexpected network"))
    with pytest.raises(ASOgenicError):
        testflight.list_beta_feedback(app_id="com.example.app", kind="OTHER")

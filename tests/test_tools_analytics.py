from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import analytics


@pytest.fixture(autouse=True)
def reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def record(kind, identifier, **attrs):
    return {"type": kind, "id": identifier, "attributes": attrs}


def setup_client():
    client = Mock()
    client.find_app_by_bundle_id.return_value = SimpleNamespace(id="apple-app")
    routes = {
        "/v1/apps/apple-app/analyticsReportRequests": [record("analyticsReportRequests", "req1", accessType="ONGOING", stoppedDueToInactivity=False)],
        "/v1/analyticsReportRequests/req1/reports": [record("analyticsReports", "report1", name="Discovery", category="APP_STORE_ENGAGEMENT")],
        "/v1/analyticsReports/report1/instances": [record("analyticsReportInstances", "instance1", granularity="DAILY", processingDate="2026-12-01")],
        "/v1/analyticsReportInstances/instance1/segments": [record("analyticsReportSegments", "segment1", checksum="abc", sizeInBytes=12,
            url="https://example.com/private-signed-url?secret=hidden")],
    }
    client.list_resource.side_effect = lambda path, params: routes[path]
    context.set_asc_client(client)
    return client, routes


def test_report_lifecycle_reads_app_scoped_chain_without_returning_signed_url():
    client, _ = setup_client()
    assert analytics.list_requests(app_id="com.example.app")["requests"][0]["id"] == "req1"
    assert analytics.list_reports(app_id="com.example.app", request_id="req1")["reports"][0]["id"] == "report1"
    instances = analytics.list_instances(app_id="com.example.app", request_id="req1", report_id="report1", granularity="DAILY")
    assert instances["instances"][0]["processing_date"] == "2026-12-01"
    assert "not necessarily" in instances["note"]
    segments = analytics.list_segments(app_id="com.example.app", request_id="req1", report_id="report1", instance_id="instance1")
    assert segments["segments"] == [{"id": "segment1", "size_bytes": 12, "checksum": "abc"}]
    assert "secret" not in str(segments)
    client.create_resource.assert_not_called()


def test_wrong_parent_and_invalid_ids_are_rejected():
    client, _ = setup_client()
    with pytest.raises(ASOgenicError, match="not associated"):
        analytics.list_segments(app_id="com.example.app", request_id="req1", report_id="report1", instance_id="other")
    client.list_resource.reset_mock()
    with pytest.raises(ASOgenicError, match="invalid resource"):
        analytics.list_reports(app_id="com.example.app", request_id="../../apps")
    client.list_resource.assert_not_called()


def test_create_request_requires_confirmation_and_reuses_existing():
    client, routes = setup_client()
    with pytest.raises(ASOgenicError, match="confirmation"):
        analytics.create_request(app_id="com.example.app", access_type="ONGOING", confirm=False)
    client.find_app_by_bundle_id.assert_not_called()
    assert analytics.create_request(app_id="com.example.app", access_type="ONGOING", confirm=True)["result"] == "already_exists"
    client.create_resource.assert_not_called()
    routes["/v1/apps/apple-app/analyticsReportRequests"] = []
    client.create_resource.return_value = {"data": record("analyticsReportRequests", "new1")}
    created = analytics.create_request(app_id="com.example.app", access_type="ONE_TIME_SNAPSHOT", confirm=True)
    assert created["request_id"] == "new1"
    client.create_resource.assert_called_once_with("analyticsReportRequests", attributes={"accessType": "ONE_TIME_SNAPSHOT"},
        relationships={"app": {"data": {"type": "apps", "id": "apple-app"}}})


def test_unknown_existing_request_state_does_not_create_duplicate():
    client, routes = setup_client()
    routes["/v1/apps/apple-app/analyticsReportRequests"][0]["attributes"].pop("stoppedDueToInactivity")
    result = analytics.create_request(app_id="com.example.app", access_type="ONGOING", confirm=True)
    assert result["result"] == "existing_status_unknown"
    client.create_resource.assert_not_called()


def test_new_snapshot_can_be_explicitly_requested():
    client, routes = setup_client()
    routes["/v1/apps/apple-app/analyticsReportRequests"][0]["attributes"]["accessType"] = "ONE_TIME_SNAPSHOT"
    client.create_resource.return_value = {"data": record("analyticsReportRequests", "new-snapshot")}
    result = analytics.create_request(app_id="com.example.app", access_type="ONE_TIME_SNAPSHOT",
                                      confirm=True, reuse_existing=False)
    assert result["request_id"] == "new-snapshot"
    client.create_resource.assert_called_once()


def test_create_request_uses_apple_json_api_and_resolved_app():
    import json

    import httpx
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from asogenic.config import ASCCredentials
    from asogenic.services.asc_auth import ASCTokenCache
    from asogenic.services.asc_client import ASCClient

    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["authorization"].startswith("Bearer ")
        if request.url.path == "/v1/apps":
            assert request.url.params["filter[bundleId]"] == "com.example.app"
            return httpx.Response(200, json={"data": [{"id": "apple-app", "attributes": {
                "bundleId": "com.example.app", "name": "Example", "primaryLocale": "en-US"}}]})
        if request.method == "GET":
            assert request.url.path == "/v1/apps/apple-app/analyticsReportRequests"
            return httpx.Response(200, json={"data": []})
        assert request.url.path == "/v1/analyticsReportRequests"
        assert json.loads(request.content) == {"data": {"type": "analyticsReportRequests",
            "attributes": {"accessType": "ONGOING"}, "relationships": {
                "app": {"data": {"type": "apps", "id": "apple-app"}}}}}
        return httpx.Response(201, json={"data": record("analyticsReportRequests", "req-new")})

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    client = ASCClient(ASCTokenCache(ASCCredentials(key_id="K", issuer_id="I", p8_pem=pem)),
                       transport=httpx.MockTransport(handler))
    context.set_asc_client(client)
    assert analytics.create_request(app_id="com.example.app", access_type="ONGOING", confirm=True)["request_id"] == "req-new"
    assert [request.method for request in calls] == ["GET", "GET", "POST"]


def test_filters_reject_bad_dates_and_enum_values_before_network():
    client, _ = setup_client()
    with pytest.raises(ASOgenicError):
        analytics.list_instances(app_id="app", request_id="req1", report_id="report1", processing_date="2026-02-30")
    with pytest.raises(ASOgenicError):
        analytics.list_reports(app_id="app", request_id="req1", category="bogus")
    client.find_app_by_bundle_id.assert_not_called()


def _download_fixture(monkeypatch):
    import gzip
    import hashlib
    import io

    client, routes = setup_client()
    content = gzip.compress(b"Date\tCount\n2026-12-01\t42\n")
    attrs = routes["/v1/analyticsReportInstances/instance1/segments"][0]["attributes"]
    attrs.update({"url": "https://reports.s3.us-west-2.amazonaws.com/file?secret=private",
                  "sizeInBytes": len(content), "checksum": hashlib.md5(content).hexdigest()})

    class Response(io.BytesIO):
        status = 200

    monkeypatch.setattr(analytics, "_open_signed_url", lambda url: Response(content))
    return client, routes, content


def _download(**kwargs):
    return analytics.download_segment(app_id="com.example.app", request_id="req1", report_id="report1",
                                      instance_id="instance1", segment_id="segment1", **kwargs)


def test_download_verifies_checksum_and_never_returns_signed_url(monkeypatch):
    import base64
    import hashlib

    _, _, content = _download_fixture(monkeypatch)
    result = _download()
    assert base64.b64decode(result["data_base64"]) == content
    assert result["sha256"] == hashlib.sha256(content).hexdigest()
    assert result["checksum_verified"] and result["size_verified"]
    assert "secret" not in str(result)


def test_download_checks_integrity_and_never_overwrites_local_file(monkeypatch, tmp_path):
    _, routes, content = _download_fixture(monkeypatch)
    destination = tmp_path / "report.gz"
    result = _download(output_path=str(destination))
    assert destination.read_bytes() == content
    assert result["output_path"] == str(destination)
    with pytest.raises(ASOgenicError, match="already exists"):
        _download(output_path=str(destination))
    assert destination.read_bytes() == content
    attrs = routes["/v1/analyticsReportInstances/instance1/segments"][0]["attributes"]
    attrs["checksum"] = "0" * 32
    with pytest.raises(ASOgenicError, match="checksum"):
        _download(output_path=str(tmp_path / "bad.gz"))
    assert not (tmp_path / "bad.gz").exists()
    assert not list(tmp_path.glob(".asogenic-report-*"))


def test_download_rejects_untrusted_urls_and_redacts_transport_errors(monkeypatch):
    import traceback

    _, routes, _ = _download_fixture(monkeypatch)
    attrs = routes["/v1/analyticsReportInstances/instance1/segments"][0]["attributes"]
    for url in ("http://127.0.0.1/secret", "https://attacker.example/path", "https://s3.amazonaws.com@attacker.example/a"):
        attrs["url"] = url
        with pytest.raises(ASOgenicError, match="unsupported"):
            _download()
    attrs["url"] = "https://reports.s3.us-west-2.amazonaws.com/file?secret=private"

    def fail(url):
        raise OSError(f"failed on {url}")

    monkeypatch.setattr(analytics, "_open_signed_url", fail)
    with pytest.raises(ASOgenicError) as error:
        _download()
    assert error.value.code == "REPORT_DOWNLOAD_FAILED"
    assert "secret=private" not in "".join(traceback.format_exception(error.value))


def test_download_rejects_foreign_segment_and_hosted_output_path_before_io(monkeypatch):
    client, _, _ = _download_fixture(monkeypatch)
    with pytest.raises(ASOgenicError, match="not associated"):
        analytics.download_segment(app_id="com.example.app", request_id="req1", report_id="report1",
                                   instance_id="instance1", segment_id="foreign")

    class HostedLike(context.LocalRuntime):
        @property
        def allows_local_files(self):
            return False

    context.configure_runtime(HostedLike())
    client.list_resource.reset_mock()
    with pytest.raises(ASOgenicError, match="only in local"):
        _download(output_path="/tmp/file.gz")
    client.list_resource.assert_not_called()


def test_signed_url_request_does_not_attach_asc_credentials_or_follow_redirects(monkeypatch):
    import io
    import urllib.request

    seen = {}

    class FakeOpener:
        def open(self, request, timeout):
            seen["request"] = request
            seen["timeout"] = timeout
            return io.BytesIO(b"data")

    def build_opener(*handlers):
        seen["handlers"] = handlers
        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    analytics._open_signed_url("https://reports.s3.us-west-2.amazonaws.com/file?token=secret")
    assert seen["request"].get_header("Authorization") is None
    assert seen["request"].get_header("Accept-encoding") == "identity"
    assert seen["handlers"][0].proxies == {}
    assert seen["handlers"][1].redirect_request(None, None, 302, "", None, "https://attacker.example") is None

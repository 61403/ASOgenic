import base64
import gzip
from unittest.mock import Mock

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from asogenic import context
from asogenic.config import ASCCredentials
from asogenic.errors import ASOgenicError
from asogenic.services.asc_auth import ASCTokenCache
from asogenic.services.asc_client import ASCClient
from asogenic.tools import sales_reports


@pytest.fixture(autouse=True)
def reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def client(handler):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return ASCClient(ASCTokenCache(ASCCredentials(key_id="K", issuer_id="I", p8_pem=pem)),
                     transport=httpx.MockTransport(handler))


def download(**overrides):
    args = {"vendor_number": "12345678", "report_type": "SALES", "report_subtype": "SUMMARY",
            "frequency": "DAILY", "report_date": "2026-12-01", "version": "1_0"}
    return sales_reports.download_sales_report(**{**args, **overrides})


def test_sales_report_request_and_vendor_scope():
    content = gzip.compress(b"SKU\tUnits\napp.one\t42\n")
    def handler(request):
        assert request.method == "GET" and request.url.path == "/v1/salesReports"
        assert request.headers["authorization"].startswith("Bearer ")
        assert request.headers["accept-encoding"] == "identity"
        assert dict(request.url.params) == {"filter[vendorNumber]": "12345678", "filter[reportType]": "SALES",
            "filter[reportSubType]": "SUMMARY", "filter[frequency]": "DAILY",
            "filter[reportDate]": "2026-12-01", "filter[version]": "1_0"}
        return httpx.Response(200, stream=httpx.ByteStream(content), headers={"content-type": "application/a-gzip"})
    context.set_asc_client(client(handler))
    result = download()
    assert result["scope"] == "vendor" and "multiple apps" in result["note"]
    assert base64.b64decode(result["data_base64"]) == content
    assert len(result["sha256"]) == 64


def test_sales_local_save_no_overwrite_or_invalid_gzip(tmp_path):
    content = gzip.compress(b"data")
    context.set_asc_client(client(lambda request: httpx.Response(200, stream=httpx.ByteStream(content))))
    path = tmp_path / "sales.gz"
    assert download(output_path=str(path))["output_path"] == str(path)
    assert path.read_bytes() == content
    with pytest.raises(ASOgenicError, match="already exists"):
        download(output_path=str(path))
    assert path.read_bytes() == content
    context.set_asc_client(client(lambda request: httpx.Response(200, stream=httpx.ByteStream(b"not gzip"))))
    with pytest.raises(ASOgenicError, match="not gzip"):
        download(output_path=str(tmp_path / "bad.gz"))
    assert not (tmp_path / "bad.gz").exists()
    assert not list(tmp_path.glob(".asogenic-report-*"))


def test_errors_and_response_size_are_bounded(monkeypatch):
    context.set_asc_client(client(lambda request: httpx.Response(404, stream=httpx.ByteStream(b'{"errors": [{"code": "NOT_FOUND", "detail": "report unavailable"}]}'))))
    with pytest.raises(ASOgenicError, match="report unavailable") as exc:
        download()
    assert exc.value.detail["status_code"] == 404
    context.set_asc_client(client(lambda request: httpx.Response(302, stream=httpx.ByteStream(b""), headers={"location": "https://attacker.example"})))
    with pytest.raises(ASOgenicError) as exc:
        download()
    assert exc.value.detail["status_code"] == 302
    monkeypatch.setattr(sales_reports, "_INLINE_LIMIT", 3)
    context.set_asc_client(client(lambda request: httpx.Response(200, stream=httpx.ByteStream(b"too long"))))
    with pytest.raises(ASOgenicError) as exc:
        download()
    assert exc.value.code == "REPORT_TOO_LARGE"


@pytest.mark.parametrize("overrides", [
    {"vendor_number": "../1"}, {"report_date": "2026-02-30"}, {"version": "../"},
    {"report_type": "invalid"}, {"report_subtype": "invalid"}, {"frequency": "invalid"},
    {"frequency": "WEEKLY", "report_date": None},
])
def test_invalid_inputs_do_not_reach_apple(overrides):
    mock = Mock()
    context.set_asc_client(mock)
    with pytest.raises(ASOgenicError):
        download(**overrides)
    mock.download_sales_report.assert_not_called()


def test_hosted_cannot_write_local_files():
    class Hosted(context.LocalRuntime):
        @property
        def allows_local_files(self):
            return False
    context.configure_runtime(Hosted())
    mock = Mock()
    context.set_asc_client(mock)
    with pytest.raises(ASOgenicError, match="only in local"):
        download(output_path="/tmp/example.gz")
    mock.download_sales_report.assert_not_called()

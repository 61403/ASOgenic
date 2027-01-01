import base64
import json
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from asogenic.errors import ASOgenicError
from asogenic.services import apple_ads_auth as auth

_HTTP_CLIENT = httpx.Client


def make_key(path):
    key = ec.generate_private_key(ec.SECP256R1())
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return key


def configure(monkeypatch, key_path):
    monkeypatch.delenv("ASOGENIC_APPLE_ADS_ACCESS_TOKEN", raising=False)
    for name, value in zip(auth._CONFIG_NAMES, ["client-id", "team-id", "key-id", str(key_path)], strict=True):
        monkeypatch.setenv(name, value)


def stream_response(status, data):
    return httpx.Response(status, stream=httpx.ByteStream(json.dumps(data).encode()))


def decode(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_oauth_request_signed_jwt_cache_expiry_and_key_rotation(monkeypatch, tmp_path):
    path = tmp_path / "ads-key.pem"
    signing_key = make_key(path)
    configure(monkeypatch, path)
    monotonic = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: monotonic[0])
    monkeypatch.setattr(auth.time, "time", lambda: 1_700_000_000)
    requests = []

    def handler(request):
        requests.append(request)
        assert str(request.url) == "https://appleid.apple.com/auth/oauth2/token"
        assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
        form = parse_qs(request.content.decode())
        assert form["grant_type"] == ["client_credentials"] and form["scope"] == ["searchadsorg"]
        assert form["client_id"] == ["client-id"]
        header, payload, signature = form["client_secret"][0].split(".")
        assert json.loads(decode(header)) == {"alg": "ES256", "kid": "key-id"}
        assert json.loads(decode(payload)) == {"iss": "team-id", "sub": "client-id", "aud": "https://appleid.apple.com",
                                               "iat": 1_700_000_000, "exp": 1_700_003_600}
        raw = decode(signature)
        signing_key.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                                        f"{header}.{payload}".encode(), ec.ECDSA(hashes.SHA256()))
        return stream_response(200, {"access_token": f"token-{len(requests)}", "expires_in": 100, "token_type": "Bearer"})

    monkeypatch.setattr(auth.httpx, "Client", lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(handler), **kwargs))
    cache = auth.LocalAdsTokenCache()
    assert cache.get_token() == cache.get_token() == "token-1"
    monotonic[0] += 91
    assert cache.get_token() == "token-2"
    signing_key = make_key(path)
    assert cache.get_token() == "token-3"
    cache.invalidate("old-token")
    assert cache.get_token() == "token-3"
    cache.invalidate("token-3")
    assert cache.get_token() == "token-4"
    assert len(requests) == 4


def test_oauth_failure_does_not_expose_credentials(monkeypatch, tmp_path):
    import traceback
    path = tmp_path / "key.pem"
    make_key(path)
    configure(monkeypatch, path)
    def handler(request):
        raise httpx.ConnectError("private-secret-should-not-appear", request=request)
    monkeypatch.setattr(auth.httpx, "Client", lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(handler), **kwargs))
    with pytest.raises(ASOgenicError) as exc:
        auth.LocalAdsTokenCache().get_token()
    assert "private-secret-should-not-appear" not in "".join(traceback.format_exception(exc.value))


def test_invalid_key_token_and_response_are_rejected(monkeypatch, tmp_path):
    path = tmp_path / "key.pem"
    configure(monkeypatch, path)
    path.write_text("not a private key")
    with pytest.raises(ASOgenicError, match="could not parse"):
        auth.LocalAdsTokenCache().get_token()
    monkeypatch.setenv("ASOGENIC_APPLE_ADS_ACCESS_TOKEN", "unsafe\nheader")
    with pytest.raises(ASOgenicError, match="invalid"):
        auth.LocalAdsTokenCache().get_token()
    monkeypatch.delenv("ASOGENIC_APPLE_ADS_ACCESS_TOKEN")
    make_key(path)
    monkeypatch.setattr(auth.httpx, "Client", lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(
        lambda request: stream_response(200, {"access_token": "abc", "expires_in": True, "token_type": "Bearer"})), **kwargs))
    with pytest.raises(ASOgenicError, match="malformed"):
        auth.LocalAdsTokenCache().get_token()


def test_missing_apple_ads_credentials_explain_configuration(monkeypatch):
    monkeypatch.delenv("ASOGENIC_APPLE_ADS_ACCESS_TOKEN", raising=False)
    for name in auth._CONFIG_NAMES:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ASOgenicError) as exc:
        auth.LocalAdsTokenCache().get_token()
    error = exc.value
    assert error.detail["provider"] == "apple_ads"
    assert error.is_credential_error is True
    assert "ASOGENIC_APPLE_ADS_ACCESS_TOKEN" in error.hint
    assert "ASOGENIC_APPLE_ADS_PRIVATE_KEY_PATH" in str(error)


def test_transient_token_service_error_is_not_a_credential_error(monkeypatch, tmp_path):
    path = tmp_path / "key.pem"
    make_key(path)
    configure(monkeypatch, path)
    monkeypatch.setattr(auth.httpx, "Client", lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(
        lambda request: stream_response(503, {"error": "unavailable"})), **kwargs))
    with pytest.raises(ASOgenicError) as exc:
        auth.LocalAdsTokenCache().get_token()
    assert exc.value.is_credential_error is False
    assert "retry later" in exc.value.hint

"""Apple Ads OAuth client-credentials exchange for the local stdio runtime."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric import utils as asym_utils

from asogenic.errors import apple_ads_auth_error

_TOKEN_URL = "https://appleid.apple.com/auth/oauth2/token"
_TOKEN_ENV = "ASOGENIC_APPLE_ADS_ACCESS_TOKEN"
_CONFIG_NAMES = ("ASOGENIC_APPLE_ADS_CLIENT_ID", "ASOGENIC_APPLE_ADS_TEAM_ID",
                 "ASOGENIC_APPLE_ADS_KEY_ID", "ASOGENIC_APPLE_ADS_PRIVATE_KEY_PATH")
_VALID_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*\Z")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _secret(client_id: str, team_id: str, key_id: str, pem: bytes, now: int) -> str:
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise apple_ads_auth_error("could not parse the Apple Ads private key") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise apple_ads_auth_error("Apple Ads private key must use the P-256 curve")
    header = {"alg": "ES256", "kid": key_id}
    claims = {"iss": team_id, "sub": client_id, "aud": "https://appleid.apple.com",
              "iat": now, "exp": now + 3600}
    signing_input = ".".join(_b64(json.dumps(part, separators=(",", ":")).encode()) for part in (header, claims))
    signature = key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = asym_utils.decode_dss_signature(signature)
    return signing_input + "." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _exchange(client_id: str, client_secret: str) -> tuple[str, int]:
    data = {"grant_type": "client_credentials", "client_id": client_id,
            "client_secret": client_secret, "scope": "searchadsorg"}
    try:
        with (httpx.Client(timeout=30, follow_redirects=False, trust_env=False) as client,
              client.stream("POST", _TOKEN_URL, data=data, headers={"Accept": "application/json",
                            "Accept-Encoding": "identity"}) as response):
            if response.status_code != 200:
                credential_error = response.status_code in (400, 401, 403)
                raise apple_ads_auth_error(
                    f"Apple Ads token exchange failed ({response.status_code})",
                    is_credential_error=credential_error,
                    hint=("check Apple Ads client ID, team ID, key ID and private key"
                          if credential_error else
                          "Apple's token service did not accept the request; retry later"),
                )
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise apple_ads_auth_error(
                    "Apple Ads token endpoint returned an unsupported response",
                    is_credential_error=False,
                    hint="retry the Apple Ads query; contact support if this response persists",
                )
            content = bytearray()
            for chunk in response.iter_raw(chunk_size=8192):
                content.extend(chunk)
                if len(content) > 65536:
                    raise apple_ads_auth_error(
                        "Apple Ads token response exceeds the size limit",
                        is_credential_error=False,
                        hint="retry the Apple Ads query; contact support if this response persists",
                    )
    except httpx.HTTPError:
        raise apple_ads_auth_error(
            "Apple Ads token exchange could not reach Apple",
            is_credential_error=False,
            hint="check connectivity to Apple's token service and retry",
        ) from None
    try:
        payload: Any = json.loads(content)
    except (ValueError, UnicodeDecodeError):
        raise apple_ads_auth_error(
            "Apple Ads token endpoint returned invalid JSON",
            is_credential_error=False,
            hint="retry the Apple Ads query; contact support if this response persists",
        ) from None
    if not isinstance(payload, dict):
        raise apple_ads_auth_error(
            "Apple Ads token endpoint returned a malformed response",
            is_credential_error=False,
            hint="retry the Apple Ads query; contact support if this response persists",
        )
    token, expires = payload.get("access_token"), payload.get("expires_in")
    if (not isinstance(token, str) or not token or len(token) > 8192 or not _VALID_TOKEN.fullmatch(token) or
        isinstance(expires, bool) or not isinstance(expires, int) or not 1 <= expires <= 86400 or
        str(payload.get("token_type", "")).lower() != "bearer"):
        raise apple_ads_auth_error(
            "Apple Ads token endpoint returned a malformed response",
            is_credential_error=False,
            hint="retry the Apple Ads query; contact support if this response persists",
        )
    return token, expires


class LocalAdsTokenCache:
    """One process-local token, replaced whenever configuration or key material changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._identity: bytes | None = None
        self._token: str | None = None
        self._expires_at = 0.0

    def get_token(self) -> str:
        explicit_token = os.environ.get(_TOKEN_ENV, "")
        if explicit_token:
            if len(explicit_token) > 8192 or not _VALID_TOKEN.fullmatch(explicit_token):
                raise apple_ads_auth_error("configured Apple Ads access token is invalid")
            return explicit_token
        values = [os.environ.get(name, "") for name in _CONFIG_NAMES]
        if not all(values):
            raise apple_ads_auth_error(
                "Apple Ads credentials are not configured",
                hint=("set ASOGENIC_APPLE_ADS_ACCESS_TOKEN, or configure "
                      "ASOGENIC_APPLE_ADS_CLIENT_ID, ASOGENIC_APPLE_ADS_TEAM_ID, "
                      "ASOGENIC_APPLE_ADS_KEY_ID and ASOGENIC_APPLE_ADS_PRIVATE_KEY_PATH"),
            )
        client_id, team_id, key_id, key_path = values
        if any(len(value) > 1024 or "\n" in value or "\r" in value for value in values):
            raise apple_ads_auth_error("Apple Ads credential configuration is invalid")
        try:
            with Path(key_path).expanduser().open("rb") as key_file:
                pem = key_file.read(65537)
        except (OSError, ValueError):
            raise apple_ads_auth_error("could not read the Apple Ads private key file") from None
        if not pem or len(pem) > 65536:
            raise apple_ads_auth_error("Apple Ads private key file is empty or too large")
        return self.get_for_credentials(client_id, team_id, key_id, pem)

    def get_for_credentials(self, client_id: str, team_id: str, key_id: str, pem: bytes) -> str:
        """Exchange and cache only for the exact supplied credential identity."""
        identity = hashlib.sha256(json.dumps([client_id, team_id, key_id]).encode() + b"\0" + pem).digest()
        with self._lock:
            if self._identity == identity and self._token is not None and time.monotonic() < self._expires_at:
                return self._token
            secret = _secret(client_id, team_id, key_id, pem, int(time.time()))
            token, lifetime = _exchange(client_id, secret)
            self._identity, self._token = identity, token
            self._expires_at = time.monotonic() + lifetime - min(60, lifetime / 10)
            return token

    def invalidate(self, token: str) -> None:
        with self._lock:
            if self._token == token:
                self._identity, self._token, self._expires_at = None, None, 0.0


local_ads_tokens = LocalAdsTokenCache()

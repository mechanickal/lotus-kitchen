"""Minimal stdlib client for the lotus/v1 API: request signing, canonical JSON and approval JWTs.

Mirrors the contract in ../README.md so the tests exercise the API exactly as the orchestrator does.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

KEY_ID = "default"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def changeset_sha256(ops: list[dict]) -> str:
    return hashlib.sha256(canonical_json(ops).encode("utf-8")).hexdigest()


def signature_headers(
    secret: str,
    method: str,
    route: str,
    body: bytes,
    *,
    timestamp: int | None = None,
    nonce: str | None = None,
    key_id: str = KEY_ID,
) -> dict[str, str]:
    timestamp_text = str(int(time.time()) if timestamp is None else timestamp)
    nonce = nonce or secrets.token_hex(16)
    canonical = "\n".join([method.upper(), route, timestamp_text, nonce, hashlib.sha256(body).hexdigest()])
    signature = hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    return {
        "X-Lotus-Key-Id": key_id,
        "X-Lotus-Timestamp": timestamp_text,
        "X-Lotus-Nonce": nonce,
        "X-Lotus-Signature": signature,
    }


SITE_ID = os.environ.get("LOTUS_SITE_ID", "lotus-kitchen")  # LOTUS_SITE_ID in the dev site's wp-config.php


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def approval_token(
    secret: str,
    cs_id: str,
    cs_sha256: str,
    *,
    sub: str = "founder-1",
    exp: int | None = None,
    jti: str | None = None,
    header: dict | None = None,
    tid: str | None = "lotus-kitchen",
    aud: str | None = SITE_ID,
) -> str:
    """HS256 JWT as the founder-approval service mints it. `header` lets tests forge bad ones;
    tid/aud=None leaves that claim out."""
    header = header or {"alg": "HS256", "typ": "JWT"}
    claims = {
        **({"tid": tid} if tid is not None else {}),
        **({"aud": aud} if aud is not None else {}),
        "cs": cs_id,
        "cs_sha256": cs_sha256,
        "sub": sub,
        "exp": int(time.time()) + 600 if exp is None else exp,
        "jti": jti or secrets.token_hex(16),
    }
    signing_input = f"{_b64url(json.dumps(header).encode())}.{_b64url(json.dumps(claims).encode())}"
    if header.get("alg") == "none":
        return signing_input + "."
    signature = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url(signature)}"


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes
    _json: Any = field(default=None, repr=False)

    def json(self) -> Any:
        if self._json is None:
            self._json = json.loads(self.body)
        return self._json

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    @property
    def code(self) -> str | None:
        """WP_Error code of an error response."""
        return self.json().get("code") if self.status >= 400 else None


# Local test servers only: never route through an outbound proxy.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(method: str, url: str, body: bytes = b"", headers: dict[str, str] | None = None) -> Response:
    request = urllib.request.Request(url, data=body or None, method=method, headers=headers or {})
    try:
        with _opener.open(request, timeout=30) as response:
            return Response(response.status, {k.lower(): v for k, v in response.headers.items()}, response.read())
    except urllib.error.HTTPError as error:
        return Response(error.code, {k.lower(): v for k, v in error.headers.items()}, error.read())


class LotusClient:
    """Signs and sends lotus/v1 requests. `rest_route=True` uses ?rest_route= (plain permalinks)."""

    def __init__(self, base_url: str, secret: str, *, rest_route: bool = False):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.rest_route = rest_route

    def url_for(self, route: str) -> str:
        if self.rest_route:
            return f"{self.base_url}/?rest_route={urllib.parse.quote(route)}"
        return f"{self.base_url}/wp-json{route}"

    def request(
        self,
        method: str,
        route: str,
        payload: Any = None,
        *,
        signed: bool = True,
        raw_body: bytes | None = None,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        **signing: Any,
    ) -> Response:
        """`signing` overrides signature inputs: timestamp, nonce, key_id, secret, signed_body, signed_route.

        `query` adds (unsigned) query parameters and `headers` extra request headers, for tampering tests.
        """
        body = raw_body if raw_body is not None else (b"" if payload is None else json.dumps(payload).encode())
        headers = ({"Content-Type": "application/json"} if body else {}) | (headers or {})
        if signed:
            headers |= signature_headers(
                signing.get("secret", self.secret),
                method,
                signing.get("signed_route", route),
                signing.get("signed_body", body),
                timestamp=signing.get("timestamp"),
                nonce=signing.get("nonce"),
                key_id=signing.get("key_id", KEY_ID),
            )
        url = self.url_for(route)
        if query:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        return http(method, url, body, headers)

    def get_settings(self) -> Response:
        return self.request("GET", "/lotus/v1/settings")

    def stage(self, ops: list[dict], cr_id: str = "cr_test") -> Response:
        return self.request("POST", "/lotus/v1/changesets", {"cr_id": cr_id, "ops": ops})

    def get_changeset(self, cs_id: str) -> Response:
        return self.request("GET", f"/lotus/v1/changesets/{cs_id}")

    def publish(self, cs_id: str, token: str) -> Response:
        return self.request("POST", f"/lotus/v1/changesets/{cs_id}/publish", {"approval_token": token})

    def rollback(self, cs_id: str) -> Response:
        return self.request("POST", f"/lotus/v1/changesets/{cs_id}/rollback")

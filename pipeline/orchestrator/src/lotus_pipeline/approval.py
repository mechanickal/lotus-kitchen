"""Founder approval tokens: HS256 JWTs bound to one tenant, one site, one changeset and its SHA-256.

The token is minted when the preview is sent and carried in the founder's
Approve button. It is single-use (jti), expires, and is useless for any other
changeset or for the same changeset with different ops. It names the tenant
(tid) and the site (aud) it is for, so a link for one client's site is refused
by every other client's pipeline and site, even if two sites ever shared a
secret by mistake. WordPress verifies it a second time with the same secret
(and its own LOTUS_SITE_ID) before applying anything.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass

HEADER = {"alg": "HS256", "typ": "JWT"}
DEFAULT_TTL_SECONDS = 7 * 24 * 3600  # matches the FounderPreview -> Expired timeout

_B64URL = re.compile(r"[A-Za-z0-9_-]*")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class ApprovalError(Exception):
    """Token is malformed, forged, expired, or bound to another changeset."""

    code = "lotus_approval_invalid"


class ApprovalReplay(ApprovalError):
    """Token was valid but its jti has already been used."""

    code = "lotus_approval_replay"


@dataclass(frozen=True)
class ApprovalClaims:
    tid: str
    aud: str
    cs: str
    cs_sha256: str
    sub: str
    exp: int
    jti: str


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    if not _B64URL.fullmatch(text) or len(text) % 4 == 1:
        raise ApprovalError("malformed base64url segment")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ApprovalError("malformed base64url segment") from exc


def mint(
    secret: str,
    *,
    tid: str,
    aud: str,
    cs_id: str,
    cs_sha256: str,
    sub: str,
    now: int,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    jti: str | None = None,
) -> str:
    claims = {
        "tid": tid,
        "aud": aud,
        "cs": cs_id,
        "cs_sha256": cs_sha256,
        "sub": sub,
        "exp": now + ttl_seconds,
        "jti": jti or secrets.token_hex(16),
    }
    signing_input = f"{_segment(HEADER)}.{_segment(claims)}"
    return f"{signing_input}.{b64url_encode(_mac(secret, signing_input))}"


def verify(token: str, secret: str, *, tid: str, aud: str, cs_id: str, cs_sha256: str, now: int) -> ApprovalClaims:
    """Check signature, algorithm, expiry, tenant, site and changeset binding. Replay is the caller's job."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ApprovalError("token must have three segments")
    header_b64, claims_b64, signature_b64 = parts
    if _json_segment(header_b64) != HEADER:
        raise ApprovalError("only HS256 JWTs are accepted")
    expected = _mac(secret, f"{header_b64}.{claims_b64}")
    if not hmac.compare_digest(expected, b64url_decode(signature_b64)):
        raise ApprovalError("bad signature")

    claims = _parse_claims(_json_segment(claims_b64))
    if claims.exp <= now:
        raise ApprovalError("token expired")
    if claims.tid != tid:
        raise ApprovalError("token is for another tenant")
    if claims.aud != aud:
        raise ApprovalError("token is for another site")
    if claims.cs != cs_id:
        raise ApprovalError("token is bound to another changeset")
    if claims.cs_sha256 != cs_sha256:
        raise ApprovalError("changeset hash does not match the approved one")
    return claims


def _parse_claims(raw: object) -> ApprovalClaims:
    if not isinstance(raw, dict):
        raise ApprovalError("claims must be an object")
    tid, aud, cs, cs_sha256, sub, exp, jti = (
        raw.get(k) for k in ("tid", "aud", "cs", "cs_sha256", "sub", "exp", "jti")
    )
    if not all(isinstance(value, str) and value for value in (tid, aud, cs, sub, jti)):
        raise ApprovalError("tid, aud, cs, sub and jti must be non-empty strings")
    if not (isinstance(cs_sha256, str) and _SHA256_HEX.fullmatch(cs_sha256)):
        raise ApprovalError("cs_sha256 must be lowercase hex SHA-256")
    if not isinstance(exp, int) or isinstance(exp, bool):
        raise ApprovalError("exp must be an integer")
    return ApprovalClaims(tid=tid, aud=aud, cs=cs, cs_sha256=cs_sha256, sub=sub, exp=exp, jti=jti)


def _segment(obj: dict) -> str:
    return b64url_encode(json.dumps(obj, separators=(",", ":")).encode("utf-8"))


def _json_segment(segment: str) -> object:
    try:
        return json.loads(b64url_decode(segment))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApprovalError("segment is not JSON") from exc


def _mac(secret: str, signing_input: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()

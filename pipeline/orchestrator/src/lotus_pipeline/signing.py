"""HMAC request signing for lotus/v1 (shared by the client and the fake server).

canonical = METHOD \\n ROUTE \\n TIMESTAMP \\n NONCE \\n hex(sha256(raw body))
signature = hex(HMAC-SHA256(secret, canonical))
"""

from __future__ import annotations

import hashlib
import hmac
import re

KEY_ID = "default"
MAX_SKEW_SECONDS = 300
NONCE_TTL_SECONDS = 600
NONCE_PATTERN = re.compile(r"[0-9a-f]{32}")

HEADER_KEY_ID = "X-Lotus-Key-Id"
HEADER_TIMESTAMP = "X-Lotus-Timestamp"
HEADER_NONCE = "X-Lotus-Nonce"
HEADER_SIGNATURE = "X-Lotus-Signature"


def canonical_request(method: str, route: str, timestamp: int | str, nonce: str, body: bytes) -> str:
    body_hash = hashlib.sha256(body).hexdigest()
    return f"{method.upper()}\n{route}\n{timestamp}\n{nonce}\n{body_hash}"


def sign(secret: str, method: str, route: str, timestamp: int | str, nonce: str, body: bytes) -> str:
    message = canonical_request(method, route, timestamp, nonce, body).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def signature_matches(
    secret: str, method: str, route: str, timestamp: int | str, nonce: str, body: bytes, signature: str
) -> bool:
    expected = sign(secret, method, route, timestamp, nonce, body)
    return hmac.compare_digest(expected, signature)

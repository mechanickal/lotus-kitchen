"""Canonical JSON and changeset hashing, byte-identical to the PHP side of lotus/v1.

PHP:    recursive ksort(SORT_STRING), then
        wp_json_encode($x, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE)
Python: json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

The two encoders only agree on a restricted value space, so anything outside it
is rejected rather than hashed differently on each side: floats (PHP and Python
print them differently), control characters and U+2028/U+2029 (PHP escapes the
latter, Python does not).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

# C0 and C1 control characters, DEL, and the two JavaScript line terminators.
FORBIDDEN_CHARS = re.compile("[\x00-\x1f\x7f-\x9f  ]")


class CanonicalError(ValueError):
    """The value cannot be canonicalised identically in PHP and Python."""


def canonical_json(value: Any) -> str:
    _check(value, "$")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def changeset_sha256(ops: list[dict[str, Any]]) -> str:
    """Hash that binds an approval to the exact ops staged in WordPress."""
    return sha256_hex(canonical_json(ops))


def _check(value: Any, path: str) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        raise CanonicalError(f"{path}: floats are not allowed")
    if isinstance(value, str):
        if FORBIDDEN_CHARS.search(value):
            raise CanonicalError(f"{path}: control characters and U+2028/U+2029 are not allowed")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalError(f"{path}: object keys must be strings")
            _check(key, f"{path}.<key>")
            _check(item, f"{path}.{key}")
        return
    raise CanonicalError(f"{path}: unsupported type {type(value).__name__}")

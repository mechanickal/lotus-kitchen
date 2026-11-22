"""The tenant's Tier 0 settings catalog and its validation rules.

The same rules run in three places: here (compiler, before staging), in the
lotus/v1 mu-plugin (server side, defence in depth) and in fake_wp (tests).
Validation returns reason codes instead of raising so the compiler can report
every problem in one round, in the contract's {op_index, field, reason} shape.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import paths
from .canonical import FORBIDDEN_CHARS

DECIMAL_PATTERN = re.compile(r"[0-9]{1,3}\.[0-9]{2}")
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# "Plain text" as lotus/v1 defines it: no angle brackets at all, not just no tags.
ANGLE_BRACKET = re.compile(r"[<>]")
# What WordPress's sanitize_text_field() rewrites on save: tabs and newlines, runs of spaces,
# and percent-encoded octets (it also trims edge spaces, checked separately).
_SANITIZE_REWRITES = re.compile(r"[\t\n\r]| {2}|%[0-9A-Fa-f]{2}")
_HOSTS_IN_PROSE = re.compile(r"hosts?:\s*(.+)$", re.IGNORECASE)

# Reason codes shared with the contract's 400 lotus_invalid error details.
UNKNOWN_KEY = "unknown_key"
NOT_A_STRING = "not_a_string"
BAD_FORMAT = "bad_format"
OUT_OF_RANGE = "out_of_range"
TOO_LONG = "too_long"
EMPTY = "empty_not_allowed"
HTML_NOT_ALLOWED = "html_not_allowed"
FORBIDDEN_CHARACTERS = "forbidden_characters"
BAD_DATE = "bad_date"
URL_NOT_ALLOWED = "url_not_allowed"


@dataclass(frozen=True)
class Setting:
    key: str
    status: str
    label: str
    type: str
    default: str
    synonyms: tuple[str, ...] = ()
    renders_on: tuple[str, ...] = ()
    notes: str = ""
    max_length: int | None = None
    allow_empty: bool = False
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    allowed_hosts: tuple[str, ...] = ()
    always_review: bool = False
    review_if_external: bool = False
    max_change_pct: int | None = None

    @property
    def is_live(self) -> bool:
        return self.status == "live"


@dataclass(frozen=True)
class Catalog:
    tenant: str
    schema_version: str
    settings: dict[str, Setting] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None, *, tenant: str | None = None) -> Catalog:
        """Load from an explicit path or from a tenant's bundle; one of the two is required."""
        if path is None:
            if tenant is None:
                raise TypeError("Catalog.load needs a path or tenant=")
            path = paths.catalog_path(tenant)
        catalog = cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
        if tenant is not None and catalog.tenant != tenant:
            raise ValueError(f"{path} belongs to tenant {catalog.tenant!r}, not {tenant!r}")
        return catalog

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Catalog:
        settings = {entry["key"]: _parse_setting(entry) for entry in raw["settings"]}
        return cls(tenant=raw.get("tenant", ""), schema_version=raw.get("schema_version", ""), settings=settings)

    def live(self, key: str) -> Setting | None:
        setting = self.settings.get(key)
        return setting if setting and setting.is_live else None

    @property
    def live_keys(self) -> list[str]:
        return [key for key, setting in self.settings.items() if setting.is_live]

    def defaults(self) -> dict[str, str]:
        return {key: self.settings[key].default for key in self.live_keys}

    def validate(self, key: str, value: Any) -> list[str]:
        """Reason codes for why `value` cannot be written to `key` (empty list = valid)."""
        setting = self.live(key)
        if setting is None:
            return [UNKNOWN_KEY]
        if not isinstance(value, str):
            return [NOT_A_STRING]
        if FORBIDDEN_CHARS.search(value):
            return [FORBIDDEN_CHARACTERS]
        if value == "" and setting.allow_empty:
            return []
        return _VALIDATORS[setting.type](setting, value)

    def is_external_url(self, key: str, value: str) -> bool:
        setting = self.live(key)
        return bool(setting and setting.type == "url" and value.startswith("https://"))

    def compact(self) -> str:
        """One line per live key, small enough to inline into every prompt."""
        return "\n".join(_compact_line(self.settings[key]) for key in self.live_keys)


def is_plain_text(value: str) -> bool:
    return not ANGLE_BRACKET.search(value) and not FORBIDDEN_CHARS.search(value)


def survives_sanitize_text_field(value: str) -> bool:
    """True when WordPress's sanitize_text_field() (the meta description's sanitizer) stores
    `value` unchanged, so the text the founder approved is the text that goes live."""
    return value == value.strip(" ") and not _SANITIZE_REWRITES.search(value)


def url_is_allowed(value: str, hosts: tuple[str, ...]) -> bool:
    """Relative path ("/x", never "//x") or https:// on an allow-listed host or subdomain."""
    if FORBIDDEN_CHARS.search(value) or "\\" in value or any(ch.isspace() for ch in value):
        return False
    if value.startswith("/"):
        return not value.startswith("//")
    if not value.startswith("https://"):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None or port is not None:
        return False
    host = (parts.hostname or "").lower()
    return any(host == allowed or host.endswith("." + allowed) for allowed in hosts)


def _validate_decimal(setting: Setting, value: str) -> list[str]:
    if not DECIMAL_PATTERN.fullmatch(value):
        return [BAD_FORMAT]
    try:
        number = Decimal(value)
    except InvalidOperation:
        return [BAD_FORMAT]
    if (setting.minimum is not None and number < setting.minimum) or (
        setting.maximum is not None and number > setting.maximum
    ):
        return [OUT_OF_RANGE]
    return []


def _validate_string(setting: Setting, value: str) -> list[str]:
    reasons = []
    if not value.strip():
        reasons.append(EMPTY)
    if setting.max_length is not None and len(value) > setting.max_length:
        reasons.append(TOO_LONG)
    if ANGLE_BRACKET.search(value):
        reasons.append(HTML_NOT_ALLOWED)
    return reasons


def _validate_date(setting: Setting, value: str) -> list[str]:
    if not DATE_PATTERN.fullmatch(value):
        return [BAD_DATE]
    try:
        date.fromisoformat(value)
    except ValueError:
        return [BAD_DATE]
    return []


def _validate_url(setting: Setting, value: str) -> list[str]:
    return [] if url_is_allowed(value, setting.allowed_hosts) else [URL_NOT_ALLOWED]


_VALIDATORS = {
    "decimal": _validate_decimal,
    "string": _validate_string,
    "date": _validate_date,
    "url": _validate_url,
}


def _parse_setting(entry: dict[str, Any]) -> Setting:
    if entry["type"] not in _VALIDATORS:
        raise ValueError(f"setting {entry['key']}: unsupported type {entry['type']!r}")
    risk = entry.get("risk") or {}
    return Setting(
        key=entry["key"],
        status=entry.get("status", "live"),
        label=entry.get("label", entry["key"]),
        type=entry["type"],
        default=entry.get("default", ""),
        synonyms=tuple(entry.get("synonyms", ())),
        renders_on=tuple(entry.get("renders_on", ())),
        notes=entry.get("notes", ""),
        max_length=entry.get("max_length"),
        allow_empty=bool(entry.get("allow_empty", False)),
        minimum=_decimal_or_none(entry.get("min")),
        maximum=_decimal_or_none(entry.get("max")),
        allowed_hosts=_allowed_hosts(entry),
        always_review=bool(risk.get("always_review", False)),
        review_if_external=bool(risk.get("always_review_if_external", False)),
        max_change_pct=risk.get("max_change_pct_without_review"),
    )


def _allowed_hosts(entry: dict[str, Any]) -> tuple[str, ...]:
    """Hosts come from `allowed_hosts`, or from the prose "...hosts: a, b, c" in `allowed`."""
    if "allowed_hosts" in entry:
        return tuple(host.lower() for host in entry["allowed_hosts"])
    for rule in entry.get("allowed", ()):
        match = _HOSTS_IN_PROSE.search(rule)
        if match:
            return tuple(host.strip().lower() for host in match.group(1).split(",") if host.strip())
    return ()


def _decimal_or_none(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _compact_line(setting: Setting) -> str:
    if setting.type == "decimal":
        kind = f"decimal {setting.minimum}-{setting.maximum}, 2 dp"
    elif setting.type == "string":
        kind = f"text max {setting.max_length} chars" + (", may be empty" if setting.allow_empty else "")
    elif setting.type == "date":
        kind = "date YYYY-MM-DD" + (", may be empty" if setting.allow_empty else "")
    else:
        kind = "url: /relative or https:// on " + ", ".join(setting.allowed_hosts)
    line = f'- {setting.key}: {setting.label} ({kind}; default "{setting.default}")'
    if setting.synonyms:
        line += f"; founders say: {', '.join(setting.synonyms)}"
    if setting.always_review or setting.review_if_external:
        line += "; always reviewed by agency staff" + (" when external" if setting.review_if_external else "")
    if setting.notes:
        line += f". {setting.notes}"
    return line

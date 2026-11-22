"""The tenant registry: the source of truth for every client the agency runs the pipeline for.

One JSON file (docs/ai-agency/tenants.json, or $LOTUS_TENANT_REGISTRY) lists each tenant's
identity, site, people and choices. It holds no secrets: those are in the vault, keyed by
tenant. The registry is validated as a whole on load, so two tenants can never share a site
id, a site URL or a sender, which is what lets the gateway map "who sent this" to exactly one
tenant (MULTI-SITE.md principle 1).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .. import paths
from ..config import Tenant

SCHEMA_VERSION = "1"
STATUSES = ("active", "paused")
PROVIDERS = ("ollama", "anthropic", "fixture")
_CURRENCY = re.compile(r"[A-Z]{3}")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class RegistryError(ValueError):
    """The registry file is malformed or breaks a cross-tenant rule (shared site, sender...)."""


class UnknownTenant(LookupError):
    pass


class TenantUnavailable(PermissionError):
    """The tenant exists but may not run (paused)."""


@dataclass(frozen=True)
class Sender:
    """An authenticated identity that speaks for a tenant: a WhatsApp number, a dashboard login."""

    channel: str
    id: str
    person: str  # who it is inside the tenant: the "sub" of approvals when this person is an approver

    @property
    def key(self) -> tuple[str, str]:
        return (self.channel, normalize_sender(self.channel, self.id))


@dataclass(frozen=True)
class ModelChoice:
    provider: str = "ollama"
    model: str | None = None  # None: the provider's own default ($LOTUS_MODEL)


@dataclass(frozen=True)
class TenantRecord:
    """Everything the agency knows about one tenant. `tenant` is what the pipeline sees."""

    tenant: Tenant
    status: str = "active"
    senders: tuple[Sender, ...] = ()
    model: ModelChoice = field(default_factory=ModelChoice)
    board_label: str | None = None  # the client's label (lane) on the shared agency board
    rate_per_hour: int = 30  # founder messages accepted per hour before the gateway says "slow down"

    @property
    def tenant_id(self) -> str:
        return self.tenant.tenant_id

    @property
    def site_id(self) -> str:
        return self.tenant.site_id

    @property
    def active(self) -> bool:
        return self.status == "active"


class TenantRegistry:
    def __init__(self, records: Iterable[TenantRecord]):
        self._records: dict[str, TenantRecord] = {}
        self._by_sender: dict[tuple[str, str], str] = {}
        sites: dict[str, str] = {}
        urls: dict[str, str] = {}
        for record in records:
            tid = record.tenant_id
            if tid in self._records:
                raise RegistryError(f"tenant {tid!r} is listed twice")
            for seen, value, what in ((sites, record.site_id, "site id"), (urls, _url_key(record), "site URL")):
                if value in seen:
                    raise RegistryError(f"{what} {value!r} belongs to both {seen[value]!r} and {tid!r}")
                seen[value] = tid
            for sender in record.senders:
                owner = self._by_sender.get(sender.key)
                if owner is not None:
                    raise RegistryError(f"sender {sender.channel}:{sender.id} belongs to both {owner!r} and {tid!r}")
                self._by_sender[sender.key] = tid
            self._records[tid] = record

    # --- loading --------------------------------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = None) -> TenantRegistry:
        path = Path(path or paths.registry_path())
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RegistryError(f"cannot read the tenant registry {path}: {exc}") from exc
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Any) -> TenantRegistry:
        if not isinstance(raw, dict) or str(raw.get("schema_version")) != SCHEMA_VERSION:
            raise RegistryError(f"registry must be an object with schema_version {SCHEMA_VERSION!r}")
        entries = raw.get("tenants")
        if not isinstance(entries, list):
            raise RegistryError("registry needs a 'tenants' list")
        return cls(parse_record(entry) for entry in entries)

    # --- lookups --------------------------------------------------------------------------------

    def get(self, tenant_id: str) -> TenantRecord:
        try:
            return self._records[tenant_id]
        except KeyError:
            raise UnknownTenant(f"no tenant {tenant_id!r} in the registry") from None

    def require_active(self, tenant_id: str) -> TenantRecord:
        record = self.get(tenant_id)
        if not record.active:
            raise TenantUnavailable(f"tenant {tenant_id!r} is {record.status}")
        return record

    def tenant_for_sender(self, channel: str, sender_id: str) -> tuple[TenantRecord, Sender]:
        """The tenant an authenticated sender speaks for. Message content plays no part in this."""
        key = (channel, normalize_sender(channel, sender_id))
        tid = self._by_sender.get(key)
        if tid is None:
            raise UnknownTenant(f"unknown sender on {channel}")
        record = self._records[tid]
        return record, next(s for s in record.senders if s.key == key)

    def ids(self) -> list[str]:
        return list(self._records)

    def records(self) -> list[TenantRecord]:
        return list(self._records.values())

    def with_record(self, record: TenantRecord) -> TenantRegistry:
        """A new registry with `record` added or replaced (validated again as a whole)."""
        return TenantRegistry([*(r for r in self._records.values() if r.tenant_id != record.tenant_id), record])

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "tenants": [record_to_dict(r) for r in self._records.values()]}


# --- parsing -------------------------------------------------------------------------------------


def parse_record(entry: Any) -> TenantRecord:
    if not isinstance(entry, dict):
        raise RegistryError("each tenant must be an object")
    tid = entry.get("tenant_id")
    try:
        paths.check_tenant_id(tid)
    except ValueError as exc:
        raise RegistryError(str(exc)) from None
    where = f"tenant {tid!r}"
    site = _object(entry, "site", where)
    site_id = site.get("site_id", tid)
    try:
        paths.check_tenant_id(site_id)
    except ValueError:
        raise RegistryError(f"{where}: site.site_id must be a lowercase slug") from None
    site_url = _string(site, "url", where)
    _check_url(site_url, f"{where} site.url")
    gateway_url = _string(entry, "gateway_url", where)
    _check_url(gateway_url, f"{where} gateway_url")
    timezone = _string(entry, "timezone", where)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise RegistryError(f"{where}: unknown timezone {timezone!r}") from None
    currency = _string(entry, "currency", where)
    if not _CURRENCY.fullmatch(currency):
        raise RegistryError(f"{where}: currency must be an ISO code like SGD")
    status = entry.get("status", "active")
    if status not in STATUSES:
        raise RegistryError(f"{where}: status must be one of {STATUSES}")

    senders = tuple(_sender(raw, where) for raw in entry.get("senders", []))
    approvers = [s.person for s in senders if s.person == entry.get("approver")]
    approver = _string(entry, "approver", where)
    if not approvers:
        raise RegistryError(f"{where}: approver {approver!r} has no sender (they could never approve)")
    staff = entry.get("staff", [])
    if not (isinstance(staff, list) and all(isinstance(s, str) and s for s in staff)):
        raise RegistryError(f"{where}: staff must be a list of board member ids")
    model_raw = entry.get("model", {})
    if not isinstance(model_raw, dict) or model_raw.get("provider", "ollama") not in PROVIDERS:
        raise RegistryError(f"{where}: model.provider must be one of {PROVIDERS}")
    prior = entry.get("prior_request_count", 0)
    rate = entry.get("rate_per_hour", 30)
    for name, value in (("prior_request_count", prior), ("rate_per_hour", rate)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise RegistryError(f"{where}: {name} must be a non-negative integer")

    tenant = Tenant(
        tenant_id=tid,
        name=_string(entry, "name", where),
        currency=currency,
        timezone=timezone,
        locale=_string(entry, "locale", where),
        site_url=site_url.rstrip("/"),
        site_id=site_id,
        gateway_url=gateway_url.rstrip("/"),
        approver_id=approver,
        prior_request_count=prior,
        staff_member_ids=tuple(staff),
    )
    return TenantRecord(
        tenant=tenant,
        status=status,
        senders=senders,
        model=ModelChoice(provider=model_raw.get("provider", "ollama"), model=model_raw.get("model")),
        board_label=entry.get("board_label"),
        rate_per_hour=rate,
    )


def record_to_dict(record: TenantRecord) -> dict[str, Any]:
    t = record.tenant
    out: dict[str, Any] = {
        "tenant_id": t.tenant_id,
        "name": t.name,
        "status": record.status,
        "site": {"url": t.site_url, "site_id": t.site_id},
        "currency": t.currency,
        "timezone": t.timezone,
        "locale": t.locale,
        "gateway_url": t.gateway_url,
        "approver": t.approver_id,
        "senders": [{"channel": s.channel, "id": s.id, "person": s.person} for s in record.senders],
        "staff": list(t.staff_member_ids),
        "model": {"provider": record.model.provider, **({"model": record.model.model} if record.model.model else {})},
        "prior_request_count": t.prior_request_count,
        "rate_per_hour": record.rate_per_hour,
    }
    if record.board_label:
        out["board_label"] = record.board_label
    return out


def normalize_sender(channel: str, sender_id: str) -> str:
    """Phone numbers compare by digits ("+65 9123-4567" == "+6591234567"); logins case-insensitively."""
    text = str(sender_id).strip()
    if channel in ("whatsapp", "sms"):
        return "+" + re.sub(r"\D", "", text)
    return text.lower()


def paused(record: TenantRecord) -> TenantRecord:
    return replace(record, status="paused")


def _sender(raw: Any, where: str) -> Sender:
    if not isinstance(raw, dict):
        raise RegistryError(f"{where}: each sender must be an object")
    sender = Sender(_string(raw, "channel", where), _string(raw, "id", where), _string(raw, "person", where))
    if sender.channel in ("whatsapp", "sms") and len(sender.key[1]) < 8:
        raise RegistryError(f"{where}: sender {sender.id!r} is not a phone number")
    return sender


def _object(entry: dict[str, Any], name: str, where: str) -> dict[str, Any]:
    value = entry.get(name)
    if not isinstance(value, dict):
        raise RegistryError(f"{where}: {name} must be an object")
    return value


def _string(entry: dict[str, Any], name: str, where: str) -> str:
    value = entry.get(name)
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(f"{where}: {name} must be a non-empty string")
    return value


def _check_url(url: str, what: str) -> None:
    """https only, except plain http on this machine for local dev sites."""
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS:
        return
    raise RegistryError(f"{what} must be https:// (or http:// on localhost for dev), got {url!r}")


def _url_key(record: TenantRecord) -> str:
    parts = urlsplit(record.tenant.site_url)
    return f"{parts.hostname}:{parts.port or ''}{parts.path.rstrip('/')}"

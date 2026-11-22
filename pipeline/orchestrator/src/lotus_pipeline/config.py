"""Runtime configuration: tenant profile, secrets and clocks."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

PIPELINE_SECRET_ENV = "LOTUS_PIPELINE_SECRET"
APPROVAL_SECRET_ENV = "LOTUS_APPROVAL_SECRET"
MIN_SECRET_LENGTH = 32


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Deterministic clock for tests, evals and demos; advance() moves time forward."""

    def __init__(self, at: datetime):
        if at.tzinfo is None:
            raise ValueError("FixedClock needs an aware datetime")
        self._at = at

    def now(self) -> datetime:
        return self._at

    def advance(self, seconds: float) -> None:
        self._at += timedelta(seconds=seconds)


def unix(clock: Clock) -> int:
    return int(clock.now().timestamp())


@dataclass(frozen=True)
class Tenant:
    """One client business, as the pipeline sees it. Production code gets this from the tenant
    registry (tenancy.registry); the defaults are the Lotus Kitchen demo profile used by tests."""

    tenant_id: str = "lotus-kitchen"
    name: str = "Lotus Kitchen"
    currency: str = "SGD"
    timezone: str = "Asia/Singapore"
    locale: str = "en-SG"
    site_url: str = "https://lotus.test"
    site_id: str = "lotus-kitchen"  # the site's own identity: "aud" in approval tokens, LOTUS_SITE_ID in wp-config
    gateway_url: str = "https://go.lotus-pipeline.example"
    approver_id: str = "owner"  # who may approve previews ("sub" in approval tokens)
    prior_request_count: int = 0  # requests handled before this store existed (migrated history)
    staff_member_ids: tuple[str, ...] = ()

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def local_now(self, clock: Clock) -> datetime:
        return clock.now().astimezone(self.tz)


@dataclass(frozen=True)
class Secrets:
    pipeline: str  # HMAC for signed lotus/v1 requests (wp-config LOTUS_PIPELINE_SECRET)
    approval: str  # HS256 key for founder approval tokens (wp-config LOTUS_APPROVAL_SECRET)

    @classmethod
    def from_env(cls) -> Secrets:
        values = {name: os.environ.get(name, "") for name in (PIPELINE_SECRET_ENV, APPROVAL_SECRET_ENV)}
        short = [name for name, value in values.items() if len(value) < MIN_SECRET_LENGTH]
        if short:
            raise ValueError(f"set {', '.join(short)} (at least {MIN_SECRET_LENGTH} characters each)")
        return cls(pipeline=values[PIPELINE_SECRET_ENV], approval=values[APPROVAL_SECRET_ENV])

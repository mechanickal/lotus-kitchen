"""Fairness and blast-radius limits shared across tenants.

ModelGate        at most N model calls at once on a shared backend (one 8 GB GPU runs one or two),
                 whichever tenant they come from. LimitedProvider puts a tenant's provider behind it.
RateLimiter      a token bucket per tenant at the gateway: a chatty client is slowed, nobody else is.
CircuitBreaker   a site that keeps failing pauses only its own queue for a while.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..llm import AgentCall, Completion, Provider, ProviderError


class ModelBusy(ProviderError):
    """The shared model stayed saturated for longer than the wait limit."""


class ModelGate:
    def __init__(self, limit: int = 1, *, wait_seconds: float = 600.0):
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self.limit = limit
        self._slots = threading.BoundedSemaphore(limit)
        self._wait = wait_seconds
        self._lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0  # the most calls ever in flight at once (tests and capacity checks)

    def __enter__(self) -> ModelGate:
        if not self._slots.acquire(timeout=self._wait):
            raise ModelBusy(f"the shared model was busy for over {self._wait:.0f}s")
        with self._lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        return self

    def __exit__(self, *_exc: object) -> None:
        with self._lock:
            self.in_flight -= 1
        self._slots.release()


class LimitedProvider:
    """A tenant's provider whose calls queue for a slot on the shared model."""

    def __init__(self, inner: Provider, gate: ModelGate):
        self.inner = inner
        self.gate = gate

    def complete(self, call: AgentCall) -> Completion:
        with self.gate:
            return self.inner.complete(call)


class RateLimiter:
    """Token bucket per tenant: `capacity` messages at once, refilled at `per_hour` an hour."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}  # tenant -> (tokens, last refill)
        self._lock = threading.Lock()

    def allow(self, tenant_id: str, per_hour: int, capacity: int | None = None) -> bool:
        if per_hour <= 0:
            return False
        capacity = capacity or max(1, min(per_hour, 10))
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(tenant_id, (float(capacity), now))
            tokens = min(float(capacity), tokens + (now - last) * per_hour / 3600)
            allowed = tokens >= 1
            self._buckets[tenant_id] = (tokens - 1 if allowed else tokens, now)
            return allowed


@dataclass
class _Breaker:
    failures: int = 0
    open_until: float = 0.0


class CircuitBreaker:
    """After `threshold` consecutive site failures a tenant is skipped for `cooldown` seconds."""

    def __init__(self, threshold: int = 3, cooldown: float = 300.0, clock: Callable[[], float] = time.monotonic):
        self.threshold, self.cooldown, self._clock = threshold, cooldown, clock
        self._state: dict[str, _Breaker] = {}
        self._lock = threading.Lock()

    def is_open(self, tenant_id: str) -> bool:
        with self._lock:
            return self._clock() < self._state.get(tenant_id, _Breaker()).open_until

    def success(self, tenant_id: str) -> None:
        with self._lock:
            self._state.pop(tenant_id, None)

    def failure(self, tenant_id: str) -> bool:
        """Count a failure; True if it opened the breaker."""
        with self._lock:
            state = self._state.setdefault(tenant_id, _Breaker())
            state.failures += 1
            if state.failures >= self.threshold:
                state.failures, state.open_until = 0, self._clock() + self.cooldown
                return True
            return False

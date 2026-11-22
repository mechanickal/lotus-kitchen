"""The front door: authenticated senders become jobs on their own tenant's queue.

The tenant always comes from who sent the message (the channel's authenticated sender id) or
from the tenant-specific link the founder was sent, never from what the message says. "Change
the price on Client B's site", sent by Client A, is a request about Client A's site.

Links: each tenant's gateway_url is its own (https://go.example/t/<tenant>), so an Approve button
reaches gateway.approve(<tenant>, cr_id, token). A tampered link that names another tenant gains
nothing: that tenant's pipeline checks the token with its own secret, its own tid/aud and a store
in which the other tenant's change request does not exist.

This module is transport-agnostic: a WhatsApp webhook or a dashboard handler authenticates the
sender, then calls these methods. The HTTP layer is a porting item (see PORTING.md).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..state import State, Store
from .jobs import JobQueue
from .limits import RateLimiter
from .registry import TenantRegistry, TenantUnavailable, UnknownTenant


class GatewayRefused(PermissionError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Accepted:
    tenant_id: str
    job_id: int
    kind: str


class Gateway:
    def __init__(self, registry: TenantRegistry, queue: JobQueue, store: Store, rate: RateLimiter | None = None):
        if store.tenant_id is not None:
            raise ValueError("the gateway needs the unscoped store")
        self.registry = registry
        self.queue = queue
        self._store = store
        self._rate = rate or RateLimiter()

    def message(self, channel: str, sender_id: str, text: str, *, message_id: str | None = None) -> Accepted:
        """A founder (or other listed person) wrote in. A reply while one question is open answers it."""
        record, sender = self._sender(channel, sender_id)
        tid = record.tenant_id
        if not self._rate.allow(tid, record.rate_per_hour):
            raise GatewayRefused("rate_limited", "Too many messages at once; we'll catch up shortly.")
        open_questions = self._store.for_tenant(tid).in_state(State.CLARIFYING)
        dedupe = f"{channel}:{message_id}" if message_id else None
        if len(open_questions) == 1:
            payload = {"cr_id": open_questions[0].cr_id, "text": text, "person": sender.person}
            return Accepted(tid, self.queue.enqueue(tid, "answer", payload, dedupe_key=dedupe), "answer")
        payload = {"text": text, "source": "founder_text", "person": sender.person, "idempotency_key": dedupe}
        return Accepted(tid, self.queue.enqueue(tid, "submit", payload, dedupe_key=dedupe), "submit")

    def approve(self, tenant_id: str, cr_id: str, token: str) -> Accepted:
        """The founder pressed Approve on /t/<tenant>/approve/<cr_id>?token=..."""
        self._link(tenant_id, cr_id)
        job = self.queue.enqueue(tenant_id, "approve", {"cr_id": cr_id}, transient={"token": token})
        return Accepted(tenant_id, job, "approve")

    def request_changes(self, tenant_id: str, cr_id: str, feedback: str) -> Accepted:
        self._link(tenant_id, cr_id)
        job = self.queue.enqueue(tenant_id, "request_changes", {"cr_id": cr_id, "feedback": feedback})
        return Accepted(tenant_id, job, "request_changes")

    def undo(self, tenant_id: str, cr_id: str) -> Accepted:
        self._link(tenant_id, cr_id)
        return Accepted(tenant_id, self.queue.enqueue(tenant_id, "undo", {"cr_id": cr_id}), "undo")

    def staff_command(
        self, cr_id: str, action: str, member_id: str, *, note: str | None = None, issued_at: int | None = None
    ) -> Accepted:
        """A verified board command (trello.StaffCommandChannel). The card's change request says which
        tenant it is; the pipeline then checks the member is on *that* tenant's staff list."""
        try:
            tid = self._store.tenant_of(cr_id)
        except KeyError:
            raise GatewayRefused("unknown_request", "Unknown change request.") from None
        record = self.registry.get(tid)
        if member_id not in record.tenant.staff_member_ids:
            raise GatewayRefused("not_assigned", f"{member_id} is not assigned to {record.tenant.name}")
        payload = {"cr_id": cr_id, "action": action, "member_id": member_id, "note": note, "issued_at": issued_at}
        return Accepted(tid, self.queue.enqueue(tid, "staff_command", payload), "staff_command")

    def tick(self) -> list[Accepted]:
        """Periodic housekeeping: one expire_stale job per active tenant."""
        return [
            Accepted(r.tenant_id, self.queue.enqueue(r.tenant_id, "expire_stale", {}), "expire_stale")
            for r in self.registry.records()
            if r.active
        ]

    def _sender(self, channel: str, sender_id: str):
        try:
            record, sender = self.registry.tenant_for_sender(channel, sender_id)
        except UnknownTenant:
            raise GatewayRefused("unknown_sender", "This number is not registered with the agency.") from None
        if not record.active:
            raise GatewayRefused("tenant_paused", f"{record.tenant.name} is paused; the agency team has been told.")
        return record, sender

    def _link(self, tenant_id: str, cr_id: str) -> None:
        try:
            self.registry.require_active(tenant_id)
        except (UnknownTenant, TenantUnavailable) as exc:
            raise GatewayRefused("tenant_unavailable", str(exc)) from None
        try:
            self._store.for_tenant(tenant_id).get(cr_id)
        except KeyError:
            # Same answer whether the request is unknown or another tenant's: nothing to learn here.
            raise GatewayRefused("unknown_request", "Unknown change request.") from None

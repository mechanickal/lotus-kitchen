"""Change-request lifecycle (README section 2.4) and its SQLite persistence.

The state machine is explicit: every move goes through `Store.transition`,
which rejects illegal edges and, in one transaction, updates the record,
writes a checkpoint and appends an audit entry. Audit and checkpoint tables
are append-only (enforced by triggers), so history cannot be rewritten.

Three edges are added to the README diagram, all implied by its text:
Publishing -> Planned (WordPress reported drift or an expired preview, nothing
applied, re-plan or re-stage), Publishing -> AgencyReview (WordPress refused
the publish) and Publishing -> FounderPreview (WordPress was busy or
unreachable and reports nothing applied, so the founder gets a fresh link).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .models import ChangeRequest, Plan, RiskResult, StagedChangeset, Targets, Verdict, from_dict, to_dict

MAX_REWORK = 2  # QA retries and founder rejections each escalate to staff after two rounds


class State(StrEnum):
    RECEIVED = "Received"
    CLARIFYING = "Clarifying"
    PLANNED = "Planned"
    AGENCY_REVIEW = "AgencyReview"
    STAGED = "Staged"
    QA = "QA"
    FOUNDER_PREVIEW = "FounderPreview"
    PUBLISHING = "Publishing"
    LIVE = "Live"
    ROLLED_BACK = "RolledBack"
    CANCELLED = "Cancelled"
    EXPIRED = "Expired"


S = State
TRANSITIONS: dict[State, frozenset[State]] = {
    S.RECEIVED: frozenset({S.CLARIFYING, S.PLANNED}),
    S.CLARIFYING: frozenset({S.RECEIVED}),
    S.PLANNED: frozenset({S.AGENCY_REVIEW, S.STAGED}),
    S.AGENCY_REVIEW: frozenset({S.PLANNED, S.STAGED, S.CANCELLED}),
    S.STAGED: frozenset({S.QA}),
    S.QA: frozenset({S.PLANNED, S.AGENCY_REVIEW, S.FOUNDER_PREVIEW}),
    S.FOUNDER_PREVIEW: frozenset({S.PLANNED, S.PUBLISHING, S.EXPIRED}),
    S.PUBLISHING: frozenset({S.LIVE, S.ROLLED_BACK, S.PLANNED, S.AGENCY_REVIEW, S.FOUNDER_PREVIEW}),
    S.LIVE: frozenset({S.ROLLED_BACK}),
    S.ROLLED_BACK: frozenset(),
    S.CANCELLED: frozenset(),
    S.EXPIRED: frozenset(),
}
# Where the workflow stops and waits for a human (LangGraph: interrupt()).
HUMAN_WAITS = frozenset({S.CLARIFYING, S.AGENCY_REVIEW, S.FOUNDER_PREVIEW})


class IllegalTransition(RuntimeError):
    def __init__(self, source: State, target: State):
        super().__init__(f"illegal transition {source.value} -> {target.value}")
        self.source = source
        self.target = target


class CommandRejected(PermissionError):
    """A human command (staff or founder) is not allowed: wrong actor, state or token."""


def can_transition(source: State, target: State) -> bool:
    return target in TRANSITIONS[source]


def check_transition(source: State, target: State) -> None:
    if not can_transition(source, target):
        raise IllegalTransition(source, target)


@dataclass
class Record:
    """Everything the orchestrator knows about one change request (the checkpoint payload)."""

    cr_id: str
    tenant_id: str
    text: str
    source: str
    state: State
    created_at: int
    updated_at: int
    idempotency_key: str | None = None
    parent_id: str | None = None
    case_id: str | None = None
    request_number: int = 0  # 1-based position among the tenant's requests (risk: first 10)
    request: ChangeRequest | None = None
    disagreements: list[str] = field(default_factory=list)
    injection_sources: list[str] = field(default_factory=list)
    repairs: list[str] = field(default_factory=list)
    targets: Targets | None = None
    plan: Plan | None = None
    risk: RiskResult | None = None
    changeset: StagedChangeset | None = None
    verdict: Verdict | None = None
    founder_message: str | None = None
    approval_jti: str | None = None
    constraints: list[str] = field(default_factory=list)
    qa_retries: int = 0
    founder_rejections: int = 0
    escalation: str | None = None
    review_since: int | None = None  # when the current plan was handed to staff
    publish_started_at: int | None = None
    split_message: bool = False  # one of several requests in a single founder message
    live_at: int | None = None

    @property
    def route(self) -> str | None:
        return self.risk.route if self.risk else None


@dataclass(frozen=True)
class AuditEntry:
    id: int
    cr_id: str
    at: int
    actor: str
    action: str
    from_state: str | None
    to_state: str | None
    detail: dict[str, Any]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS change_requests (
    cr_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    state TEXT NOT NULL,
    idempotency_key TEXT,
    parent_id TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    data TEXT NOT NULL,
    UNIQUE (tenant_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cr_id TEXT NOT NULL REFERENCES change_requests(cr_id),
    tenant_id TEXT NOT NULL,
    state TEXT NOT NULL,
    at INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cr_id TEXT NOT NULL REFERENCES change_requests(cr_id),
    tenant_id TEXT NOT NULL,
    at INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS used_approvals (
    jti TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    exp INTEGER NOT NULL,
    used_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_webhooks (
    action_id TEXT PRIMARY KEY,
    processed_at INTEGER NOT NULL
);
"""
# The SQLite stand-in for Postgres row-level security: the database itself refuses a row that names one
# tenant but points at another tenant's change request, and a change request can never change tenant.
_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS checkpoints_no_update BEFORE UPDATE ON checkpoints
    BEGIN SELECT RAISE(ABORT, 'checkpoints are append-only'); END;
CREATE TRIGGER IF NOT EXISTS checkpoints_no_delete BEFORE DELETE ON checkpoints
    BEGIN SELECT RAISE(ABORT, 'checkpoints are append-only'); END;
CREATE TRIGGER IF NOT EXISTS change_requests_tenant_fixed BEFORE UPDATE OF tenant_id ON change_requests
    WHEN NEW.tenant_id IS NOT OLD.tenant_id
    BEGIN SELECT RAISE(ABORT, 'a change request cannot move to another tenant'); END;
CREATE TRIGGER IF NOT EXISTS audit_same_tenant BEFORE INSERT ON audit
    WHEN NEW.tenant_id IS NOT (SELECT tenant_id FROM change_requests WHERE cr_id = NEW.cr_id)
    BEGIN SELECT RAISE(ABORT, 'audit row names another tenant'); END;
CREATE TRIGGER IF NOT EXISTS checkpoints_same_tenant BEFORE INSERT ON checkpoints
    WHEN NEW.tenant_id IS NOT (SELECT tenant_id FROM change_requests WHERE cr_id = NEW.cr_id)
    BEGIN SELECT RAISE(ABORT, 'checkpoint row names another tenant'); END;
"""
# Databases written before tenants had their own rows: (table, how to fill tenant_id for old rows).
_LEGACY_TENANT_COLUMNS = (
    ("checkpoints", "(SELECT tenant_id FROM change_requests c WHERE c.cr_id = checkpoints.cr_id)"),
    ("audit", "(SELECT tenant_id FROM change_requests c WHERE c.cr_id = audit.cr_id)"),
    ("used_approvals", None),  # a jti alone does not say whose it was; old ones keep '' and stay spent
)


class CrossTenantAccess(PermissionError):
    """A tenant-scoped store was asked to touch another tenant's data."""


class Store:
    """SQLite persistence for change requests, shared by every tenant in one process.

    `Store(path)` is the unscoped (operator) view. `store.for_tenant(tenant_id)` returns a view
    over the same database in which every read is filtered to that tenant and every write must
    belong to it; a change request of another tenant reads as missing (KeyError), the way a row
    hidden by row-level security does. Pipelines only ever hold a scoped view.
    """

    def __init__(self, path: str = ":memory:"):
        # Workers share one store across threads; every call holds the lock for one short transaction.
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        self._tenant: str | None = None
        self._db.execute("PRAGMA foreign_keys = ON")
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._migrate()
            self._db.executescript(_TRIGGERS)

    @property
    def tenant_id(self) -> str | None:
        """The tenant this view is scoped to, or None for the operator view."""
        return self._tenant

    def for_tenant(self, tenant_id: str) -> Store:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        if self._tenant is not None:
            if self._tenant != tenant_id:
                raise CrossTenantAccess(f"store scoped to {self._tenant!r} cannot be used for {tenant_id!r}")
            return self
        view = object.__new__(Store)
        view._db, view._lock, view._tenant = self._db, self._lock, tenant_id
        return view

    def close(self) -> None:
        self._db.close()

    def create(self, record: Record, *, actor: str) -> None:
        self._own(record.tenant_id)
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO change_requests (cr_id, tenant_id, state, idempotency_key, parent_id, created_at,"
                " updated_at, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.cr_id,
                    record.tenant_id,
                    record.state.value,
                    record.idempotency_key,
                    record.parent_id,
                    record.created_at,
                    record.updated_at,
                    _dump(record),
                ),
            )
            self._append(record, actor=actor, action="received", source=None, detail={"source": record.source})

    def transition(self, record: Record, target: State, *, actor: str, at: int, detail: dict[str, Any]) -> None:
        self._own(record.tenant_id)
        source = record.state
        check_transition(source, target)
        record.state, record.updated_at = target, at
        try:
            with self._lock, self._db:
                self._save(record)
                self._append(record, actor=actor, action="transition", source=source, detail=detail)
        except sqlite3.Error:
            record.state = source
            raise

    def checkpoint(self, record: Record, *, actor: str, action: str, at: int, detail: dict[str, Any]) -> None:
        """Persist an in-state update (e.g. a re-plan while Planned) with its own audit entry."""
        self._own(record.tenant_id)
        record.updated_at = at
        with self._lock, self._db:
            self._save(record)
            self._append(record, actor=actor, action=action, source=record.state, detail=detail)

    def get(self, cr_id: str) -> Record:
        row = self._one(f"SELECT data FROM change_requests WHERE cr_id = ?{self._and_tenant()}", self._params((cr_id,)))
        if row is None:
            raise KeyError(cr_id)
        return _load(row[0])

    def tenant_of(self, cr_id: str) -> str:
        """Which tenant a change request belongs to (operator view: e.g. routing a staff command)."""
        row = self._one(
            f"SELECT tenant_id FROM change_requests WHERE cr_id = ?{self._and_tenant()}", self._params((cr_id,))
        )
        if row is None:
            raise KeyError(cr_id)
        return row[0]

    def by_idempotency_key(self, tenant_id: str, key: str) -> list[Record]:
        self._own(tenant_id)
        parent = self._one(
            "SELECT cr_id FROM change_requests WHERE tenant_id = ? AND idempotency_key = ?", (tenant_id, key)
        )
        if parent is None:
            return []
        rows = self._all(
            "SELECT data FROM change_requests WHERE tenant_id = ? AND (cr_id = ? OR parent_id = ?)"
            " ORDER BY created_at, rowid",
            (tenant_id, parent[0], parent[0]),
        )
        return [_load(row[0]) for row in rows]

    def in_state(self, state: State) -> list[Record]:
        rows = self._all(
            f"SELECT data FROM change_requests WHERE state = ?{self._and_tenant()} ORDER BY rowid",
            self._params((state.value,)),
        )
        return [_load(row[0]) for row in rows]

    def count_requests(self, tenant_id: str) -> int:
        self._own(tenant_id)
        return self._one("SELECT COUNT(*) FROM change_requests WHERE tenant_id = ?", (tenant_id,))[0]

    def tenants(self) -> list[str]:
        """Tenants with at least one change request (operator view; a scoped view sees only itself)."""
        rows = self._all(
            f"SELECT DISTINCT tenant_id FROM change_requests WHERE 1 = 1{self._and_tenant()}", self._params(())
        )
        return sorted(row[0] for row in rows)

    def audit(self, cr_id: str) -> list[AuditEntry]:
        rows = self._all(
            "SELECT id, cr_id, at, actor, action, from_state, to_state, detail FROM audit"
            f" WHERE cr_id = ?{self._and_tenant()} ORDER BY id",
            self._params((cr_id,)),
        )
        return [AuditEntry(*row[:7], detail=json.loads(row[7])) for row in rows]

    def checkpoints(self, cr_id: str) -> list[tuple[str, Record]]:
        rows = self._all(
            f"SELECT state, data FROM checkpoints WHERE cr_id = ?{self._and_tenant()} ORDER BY id",
            self._params((cr_id,)),
        )
        return [(state, _load(data)) for state, data in rows]

    def consume_approval(self, jti: str, exp: int, at: int) -> bool:
        """Record a used approval jti for this view's tenant. False if it was used before (replay)."""
        tenant = self._require_scope("consume_approval")
        try:
            with self._lock, self._db:
                self._db.execute(
                    "INSERT INTO used_approvals (jti, tenant_id, exp, used_at) VALUES (?, ?, ?, ?)",
                    (jti, tenant, exp, at),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def claim_webhook_action(self, action_id: str, at: int) -> bool:
        """Record a processed Trello action id. False if it was processed before (a replay).
        The agency board is shared by all tenants, so action ids are global."""
        try:
            with self._lock, self._db:
                self._db.execute(
                    "INSERT INTO processed_webhooks (action_id, processed_at) VALUES (?, ?)", (action_id, at)
                )
        except sqlite3.IntegrityError:
            return False
        return True

    # --- scoping helpers ---------------------------------------------------------------------------

    def _own(self, tenant_id: str) -> None:
        if self._tenant is not None and tenant_id != self._tenant:
            raise CrossTenantAccess(f"store scoped to {self._tenant!r} refused data of tenant {tenant_id!r}")

    def _require_scope(self, what: str) -> str:
        if self._tenant is None:
            raise CrossTenantAccess(f"{what} needs a tenant-scoped store (store.for_tenant(...))")
        return self._tenant

    def _and_tenant(self) -> str:
        # The tenant id is bound as a parameter by _one/_all, never formatted into the SQL.
        return "" if self._tenant is None else " AND tenant_id = ?"

    def _params(self, params: tuple[Any, ...]) -> tuple[Any, ...]:
        return params if self._tenant is None else (*params, self._tenant)

    def _one(self, sql: str, params: tuple[Any, ...]) -> Any:
        with self._lock:
            return self._db.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple[Any, ...]) -> list[Any]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def _migrate(self) -> None:
        """Add tenant_id to tables written before it existed, filling it in from the change request."""
        for table, fill in _LEGACY_TENANT_COLUMNS:
            columns = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            if "tenant_id" in columns:
                continue
            with self._db:
                # The append-only triggers would block the backfill; they are recreated right after.
                self._db.execute(f"DROP TRIGGER IF EXISTS {table}_no_update")
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT NOT NULL DEFAULT ''")
                if fill:
                    self._db.execute(f"UPDATE {table} SET tenant_id = COALESCE({fill}, '')")

    def _save(self, record: Record) -> None:
        data = _dump(record)
        self._db.execute(
            "UPDATE change_requests SET state = ?, updated_at = ?, data = ? WHERE cr_id = ? AND tenant_id = ?",
            (record.state.value, record.updated_at, data, record.cr_id, record.tenant_id),
        )
        self._db.execute(
            "INSERT INTO checkpoints (cr_id, tenant_id, state, at, data) VALUES (?, ?, ?, ?, ?)",
            (record.cr_id, record.tenant_id, record.state.value, record.updated_at, data),
        )

    def _append(self, record: Record, *, actor: str, action: str, source: State | None, detail: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO audit (cr_id, tenant_id, at, actor, action, from_state, to_state, detail)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.cr_id,
                record.tenant_id,
                record.updated_at,
                actor,
                action,
                source.value if source else None,
                record.state.value,
                json.dumps(detail, ensure_ascii=False, sort_keys=True),
            ),
        )


def _dump(record: Record) -> str:
    return json.dumps(to_dict(record), ensure_ascii=False, sort_keys=True)


def _load(data: str) -> Record:
    return from_dict(Record, json.loads(data))

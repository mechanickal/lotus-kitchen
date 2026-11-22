"""Per-tenant job queues and the workers that drain them.

A job is one thing to do for one tenant: a founder message, an answer, an approval, a staff
command. Jobs live in SQLite (Postgres in production) so a crash loses nothing.

Scheduling rules (MULTI-SITE.md principle 5):
  * one job at a time per tenant: a site's requests run in order, so drift checks and undo stay simple;
  * round-robin across tenants: the tenant served longest ago goes next, so a client with fifty queued
    messages cannot starve a client with one;
  * different tenants run in parallel, limited by the shared model (limits.ModelGate).

Bearer secrets (a founder's approval token) are never written to the queue: they ride along in
memory as `transient` values and only their SHA-256 is stored. If the process restarts before the
job runs, the job fails with "press Approve again"; the token was never spent, so that is safe.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..llm import ProviderError
from ..wp_client import TransportError
from .factory import PipelineFactory
from .limits import CircuitBreaker
from .registry import TenantUnavailable, UnknownTenant

KINDS = ("submit", "answer", "approve", "request_changes", "undo", "staff_command", "expire_stale")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed
    enqueued_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    claim_seq INTEGER,                      -- order in which jobs were handed to workers
    attempts INTEGER NOT NULL DEFAULT 0,
    result TEXT,
    error TEXT,
    dedupe_key TEXT,
    UNIQUE (tenant_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS jobs_queued ON jobs (status, tenant_id, id);
"""


@dataclass(frozen=True)
class Job:
    id: int
    tenant_id: str
    kind: str
    payload: dict[str, Any]
    attempts: int
    transient: dict[str, str] = field(default_factory=dict, repr=False)


class JobQueue:
    def __init__(self, path: str = ":memory:", clock: Callable[[], float] = time.time):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()
        self._clock = clock
        self._transient: dict[int, dict[str, str]] = {}

    def enqueue(
        self,
        tenant_id: str,
        kind: str,
        payload: dict[str, Any],
        *,
        dedupe_key: str | None = None,
        transient: dict[str, str] | None = None,
    ) -> int:
        """Add a job; with a dedupe_key a redelivered message returns the existing job's id.
        `transient` values are kept in memory only (their SHA-256 goes in the payload)."""
        transient = dict(transient or {})
        payload = payload | {f"{k}_sha256": hashlib.sha256(v.encode()).hexdigest() for k, v in transient.items()}
        if kind not in KINDS:
            raise ValueError(f"unknown job kind {kind!r}")
        with self._lock:
            if dedupe_key is not None:
                row = self._db.execute(
                    "SELECT id FROM jobs WHERE tenant_id = ? AND dedupe_key = ?", (tenant_id, dedupe_key)
                ).fetchone()
                if row:
                    return row[0]
            cursor = self._db.execute(
                "INSERT INTO jobs (tenant_id, kind, payload, enqueued_at, dedupe_key) VALUES (?, ?, ?, ?, ?)",
                (tenant_id, kind, json.dumps(payload, ensure_ascii=False), self._clock(), dedupe_key),
            )
            if transient:
                self._transient[cursor.lastrowid] = transient
            return cursor.lastrowid

    def claim(self, skip: Callable[[str], bool] = lambda _tenant: False) -> Job | None:
        """Hand out the next job: oldest job of the tenant served longest ago, never two at once per tenant."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                candidates = self._db.execute(
                    """
                    SELECT q.tenant_id, MIN(q.id),
                           (SELECT MAX(claim_seq) FROM jobs s WHERE s.tenant_id = q.tenant_id) AS last_served
                    FROM jobs q
                    WHERE q.status = 'queued'
                      AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.tenant_id = q.tenant_id AND r.status = 'running')
                    GROUP BY q.tenant_id
                    ORDER BY last_served IS NOT NULL, last_served, MIN(q.id)
                    """
                ).fetchall()
                choice = next(((tid, job_id) for tid, job_id, _ in candidates if not skip(tid)), None)
                if choice is None:
                    self._db.execute("COMMIT")
                    return None
                seq = self._db.execute("SELECT COALESCE(MAX(claim_seq), 0) + 1 FROM jobs").fetchone()[0]
                self._db.execute(
                    "UPDATE jobs SET status = 'running', started_at = ?, claim_seq = ?, attempts = attempts + 1"
                    " WHERE id = ?",
                    (self._clock(), seq, choice[1]),
                )
                row = self._db.execute(
                    "SELECT id, tenant_id, kind, payload, attempts FROM jobs WHERE id = ?", (choice[1],)
                ).fetchone()
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return Job(row[0], row[1], row[2], json.loads(row[3]), row[4], self._transient.get(row[0], {}))

    def finish(self, job_id: int, result: dict[str, Any]) -> None:
        self._end(job_id, "done", result=json.dumps(result, ensure_ascii=False))

    def fail(self, job_id: int, error: str) -> None:
        self._end(job_id, "failed", error=error)

    def release(self, job_id: int) -> None:
        """Put a running job back (e.g. its site's breaker is open); it keeps its place in line."""
        with self._lock:
            self._db.execute("UPDATE jobs SET status = 'queued', started_at = NULL WHERE id = ?", (job_id,))

    def requeue_stale(self, older_than_seconds: float) -> int:
        """Jobs left 'running' by a worker that died go back to the queue."""
        with self._lock:
            cursor = self._db.execute(
                "UPDATE jobs SET status = 'queued', started_at = NULL WHERE status = 'running' AND started_at < ?",
                (self._clock() - older_than_seconds,),
            )
            return cursor.rowcount

    def status(self, job_id: int) -> dict[str, Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT tenant_id, kind, status, attempts, result, error FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        tid, kind, status, attempts, result, error = row
        return {
            "tenant_id": tid,
            "kind": kind,
            "status": status,
            "attempts": attempts,
            "result": json.loads(result) if result else None,
            "error": error,
        }

    def pending(self, tenant_id: str | None = None) -> int:
        sql, args = "SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')", ()
        if tenant_id is not None:
            sql, args = sql + " AND tenant_id = ?", (tenant_id,)
        with self._lock:
            return self._db.execute(sql, args).fetchone()[0]

    def _end(self, job_id: int, status: str, *, result: str | None = None, error: str | None = None) -> None:
        with self._lock:
            self._transient.pop(job_id, None)
            self._db.execute(
                "UPDATE jobs SET status = ?, finished_at = ?, result = ?, error = ? WHERE id = ?",
                (status, self._clock(), result, error, job_id),
            )


class LostApproval(RuntimeError):
    pass


@dataclass(frozen=True)
class Outgoing:
    """A message for a founder, produced by a job. The approval token travels only here."""

    tenant_id: str
    cr_id: str
    text: str
    approval_token: str | None = None


@dataclass
class Worker:
    """Stateless: each job gets a pipeline built for its tenant only, run to the next human wait."""

    queue: JobQueue
    factory: PipelineFactory
    deliver: Callable[[Outgoing], None] = lambda _message: None
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)

    def run_once(self) -> Job | None:
        job = self.queue.claim(skip=self.breaker.is_open)
        if job is None:
            return None
        try:
            pipeline = self.factory.pipeline_for(job.tenant_id)
            result = _dispatch(pipeline, job)
        except (UnknownTenant, TenantUnavailable) as exc:
            self.queue.fail(job.id, f"{type(exc).__name__}: {exc}")
            return job
        except (TransportError, ProviderError) as exc:
            # The site or model is unreachable: count it against this tenant only.
            self.breaker.failure(job.tenant_id)
            self.queue.fail(job.id, f"{type(exc).__name__}: {exc}")
            return job
        except Exception as exc:  # a failed job must not take the worker (and every other tenant) down
            self.queue.fail(job.id, f"{type(exc).__name__}: {exc}")
            return job
        self.breaker.success(job.tenant_id)
        for message in pipeline.outbox:
            self.deliver(Outgoing(job.tenant_id, message.cr_id, message.text, message.approval_token))
        self.queue.finish(job.id, result)
        return job

    def drain(self, max_jobs: int | None = None) -> int:
        done = 0
        while max_jobs is None or done < max_jobs:
            if self.run_once() is None:
                break
            done += 1
        return done


def run_pool(workers: list[Worker]) -> int:
    """Run several workers on threads until the queue is empty (tests, demos, a small box)."""
    counts = [0] * len(workers)

    def loop(index: int) -> None:
        counts[index] = workers[index].drain()

    threads = [threading.Thread(target=loop, args=(i,), daemon=True) for i in range(len(workers))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return sum(counts)


def _dispatch(pipeline: Any, job: Job) -> dict[str, Any]:
    p = job.payload
    if job.kind == "submit":
        records = pipeline.submit(
            p["text"],
            source=p.get("source", "founder_text"),
            idempotency_key=p.get("idempotency_key"),
            case_id=p.get("case_id"),
        )
        return {"records": [{"cr_id": r.cr_id, "state": r.state.value} for r in records]}
    if job.kind == "answer":
        record = pipeline.answer(p["cr_id"], p["text"])
    elif job.kind == "approve":
        token = job.transient.get("token")
        if token is None or hashlib.sha256(token.encode()).hexdigest() != p.get("token_sha256"):
            raise LostApproval("the approval was not carried over a restart; press Approve again")
        record = pipeline.approve(p["cr_id"], token)
    elif job.kind == "request_changes":
        record = pipeline.request_changes(p["cr_id"], p["feedback"])
    elif job.kind == "undo":
        record = pipeline.undo(p["cr_id"], actor=p.get("actor", "founder"))
    elif job.kind == "staff_command":
        record = pipeline.staff_command(p["cr_id"], p["action"], p["member_id"], p.get("note"), p.get("issued_at"))
    else:  # expire_stale
        return {"records": [{"cr_id": r.cr_id, "state": r.state.value} for r in pipeline.expire_stale()]}
    return {"records": [{"cr_id": record.cr_id, "state": record.state.value}]}

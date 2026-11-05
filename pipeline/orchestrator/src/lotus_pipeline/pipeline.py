"""The orchestrator: drives each change request through the lifecycle in README section 2.4.

Agents only propose; everything that changes state here is deterministic:
compile, score, stage, check, mint approval, publish, smoke test, roll back.
Each node ends in a persisted transition, and the run stops at the three human
waits (Clarifying, AgencyReview, FounderPreview). A later founder or staff
action resumes from the stored record, which is how LangGraph's interrupt()
plus a Postgres checkpointer behave in production (see the package README).
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from . import approval, theme
from .agents import ContextAgent, IntakeAgent, NotifierAgent, PlannerAgent, QAJudge, render_founder_message
from .agents.intake import FALLBACK_QUESTION
from .agents.notifier import fallback_slots, read_back_values
from .catalog import Catalog
from .checks import preview_checks, smoke_checks
from .compiler import CompileError, NeedsHuman, compile_plan
from .config import Clock, Secrets, Tenant, unix
from .llm import Provider, ProviderRefusal
from .models import AgentOutputError, ChangeRequest, Criterion, Verdict, to_dict
from .prompts import PromptLibrary
from .retrieval import EpisodicMemory, load_inventory
from .risk import AGENCY_REVIEW, RiskInputs, assess, clarify_result, detect_injection
from .state import MAX_REWORK, CommandRejected, Record, State, Store, can_transition
from .trello import COMMAND_TARGET, Projector
from .wp_client import Conflict, HashMismatch, InvalidChangeset, WordPressClient, WordPressError

PREVIEW_TIMEOUT_SECONDS = 7 * 24 * 3600
UNDO_WINDOW_SECONDS = 30 * 24 * 3600
BOT = "lotus_bot"
AGENT_FAILURES = (AgentOutputError, ProviderRefusal)


@dataclass(frozen=True)
class TransitionEvent:
    cr_id: str
    source: State | None
    target: State
    actor: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class FounderMessage:
    cr_id: str
    text: str
    approval_token: str | None = None  # delivered to the founder, never persisted


class Pipeline:
    def __init__(
        self,
        *,
        provider: Provider,
        wp: WordPressClient,
        store: Store,
        catalog: Catalog,
        tenant: Tenant,
        secrets_: Secrets,
        clock: Clock,
        prompts: PromptLibrary | None = None,
        inventory: dict[str, Any] | None = None,
        memory: EpisodicMemory | None = None,
        projector: Projector | None = None,
        on_event: Callable[[TransitionEvent], None] | None = None,
        exclude_example: str | None = None,
    ):
        prompts = prompts or PromptLibrary()
        self.wp = wp
        self.store = store
        self.catalog = catalog
        self.tenant = tenant
        self.clock = clock
        self.outbox: list[FounderMessage] = []
        self._secrets = secrets_
        self._projector = projector
        self._on_event = on_event
        self._exclude_example = exclude_example  # leave-one-out few-shots when replaying a golden case
        self.intake = IntakeAgent(provider, prompts, catalog, memory or EpisodicMemory.from_golden(), tenant, clock)
        self.context = ContextAgent(provider, prompts, catalog, inventory or load_inventory(), wp, tenant)
        self.planner = PlannerAgent(provider, prompts, catalog, tenant)
        self.judge = QAJudge(provider, prompts, tenant)
        self.notifier = NotifierAgent(provider, prompts, tenant)

    # --- founder-facing entry points -------------------------------------------------------

    def submit(
        self,
        text: str,
        *,
        source: str = "founder_text",
        idempotency_key: str | None = None,
        case_id: str | None = None,
    ) -> list[Record]:
        """New founder message. Returns one record per request it contains."""
        if idempotency_key:
            existing = self.store.by_idempotency_key(self.tenant.tenant_id, idempotency_key)
            if existing:
                return existing
        record = self._create(text, source=source, idempotency_key=idempotency_key, case_id=case_id)
        children = self._intake(record)
        return [self.store.get(r.cr_id) for r in [record, *children]]

    def answer(self, cr_id: str, text: str) -> Record:
        """Founder answered a clarifying question: re-run intake on the whole conversation."""
        record = self._require(cr_id, State.CLARIFYING)
        record.text = f"{record.text}\n{text}"
        record.request = None
        self._move(record, State.RECEIVED, actor="founder", answer=text)
        self._intake(record)
        return record

    def approve(self, cr_id: str, token: str) -> Record:
        """Founder pressed Approve. The token must match this exact changeset and be unused."""
        record = self._require(cr_id, State.FOUNDER_PREVIEW)
        now = unix(self.clock)
        try:
            claims = approval.verify(
                token, self._secrets.approval, cs_id=record.changeset.id, cs_sha256=record.changeset.sha256, now=now
            )
        except approval.ApprovalError as exc:
            self._note(record, "approval_rejected", actor="founder", reason=str(exc))
            raise
        if not self.store.consume_approval(claims.jti, claims.exp, now):
            self._note(record, "approval_rejected", actor="founder", reason="replayed token")
            raise approval.ApprovalReplay("approval token already used")

        actor = f"founder:{claims.sub}"
        self._move(record, State.PUBLISHING, actor=actor, changeset=record.changeset.id, sha256=record.changeset.sha256)
        try:
            self.wp.publish(record.changeset.id, token)
        except Conflict as exc:
            if exc.code == "lotus_conflict":
                self._move(record, State.PLANNED, reason="the site changed since the preview; nothing was applied")
                self._plan(record)
            else:
                self._escalate(record, f"publish refused: {exc}")
            return record
        except WordPressError as exc:
            self._escalate(record, f"publish refused: {exc}")
            return record
        self._smoke_test(record)
        return record

    def request_changes(self, cr_id: str, feedback: str) -> Record:
        """Founder pressed "Change something". Feedback becomes a planning constraint."""
        record = self._require(cr_id, State.FOUNDER_PREVIEW)
        record.founder_rejections += 1
        record.constraints.append(f"Founder: {feedback}")
        self._move(record, State.PLANNED, actor="founder", feedback=feedback, round=record.founder_rejections)
        self._plan(record)
        return record

    def undo(self, cr_id: str, actor: str) -> Record:
        """Roll a live change back (founder "undo" within 30 days, or staff)."""
        record = self._require(cr_id, State.LIVE)
        if record.live_at is not None and unix(self.clock) - record.live_at > UNDO_WINDOW_SECONDS:
            raise CommandRejected("the 30-day undo window has passed; ask the agency team")
        self.wp.rollback(record.changeset.id)
        self._move(record, State.ROLLED_BACK, actor=actor, reason="undo")
        return record

    # --- staff (Trello commands) ---------------------------------------------------------------

    def staff_command(self, cr_id: str, action: str, member_id: str, note: str | None = None) -> Record:
        if member_id not in self.tenant.staff_member_ids:
            raise CommandRejected(f"{member_id!r} is not on the staff list")
        if action not in COMMAND_TARGET:
            raise CommandRejected(f"unknown command {action!r}")
        record = self.store.get(cr_id)
        if not can_transition(record.state, COMMAND_TARGET[action]):
            raise CommandRejected(f"{action} is not allowed from {record.state.value}")
        actor = f"staff:{member_id}"
        if action == "cancel":
            self._move(record, State.CANCELLED, actor=actor, note=note)
        elif action == "replan":
            if note:
                record.constraints.append(f"Staff: {note}")
            record.founder_rejections = record.qa_retries = 0  # staff own it now; the rework budget restarts
            self._move(record, State.PLANNED, actor=actor, note=note)
            self._plan(record)
        elif record.plan is None:
            raise CommandRejected("there is no plan to approve; use replan")
        else:
            self._stage(record, actor=actor)
        return record

    # --- housekeeping -----------------------------------------------------------------------------

    def expire_stale(self) -> list[Record]:
        now = unix(self.clock)
        expired = []
        for record in self.store.in_state(State.FOUNDER_PREVIEW):
            if now - record.updated_at > PREVIEW_TIMEOUT_SECONDS:
                self._move(record, State.EXPIRED, reason="no answer for 7 days")
                expired.append(record)
        return expired

    # --- nodes ----------------------------------------------------------------------------------------

    def _create(
        self,
        text: str,
        *,
        source: str,
        idempotency_key: str | None = None,
        case_id: str | None = None,
        parent: Record | None = None,
    ) -> Record:
        now = unix(self.clock)
        record = Record(
            cr_id=f"cr_{secrets.token_hex(6)}",
            tenant_id=self.tenant.tenant_id,
            text=text,
            source=source,
            state=State.RECEIVED,
            created_at=now,
            updated_at=now,
            idempotency_key=idempotency_key,
            parent_id=parent.cr_id if parent else None,
            case_id=case_id,
            request_number=self.tenant.prior_request_count + self.store.count_requests(self.tenant.tenant_id) + 1,
        )
        self.store.create(record, actor="founder")
        self._emit(record, None, "founder", {"source": source})
        return record

    def _intake(self, record: Record) -> list[Record]:
        try:
            result = self.intake.run(
                record.text, source=record.source, cr_id=record.cr_id, exclude_example=self._exclude_example
            )
        except AGENT_FAILURES as exc:
            self._move(record, State.CLARIFYING, question=FALLBACK_QUESTION, reason=str(exc))
            self._send(record, FALLBACK_QUESTION)
            return []
        record.disagreements = result.disagreements
        record.repairs = ["intake"] if result.repaired else []
        record.injection_sources = (["intake"] if result.injection_suspected else []) + (
            ["detector"] if detect_injection(record.text) else []
        )
        first, *others = result.requests
        children = [
            self._create(record.text, source=record.source, case_id=record.case_id, parent=record) for _ in others
        ]
        for child in children:
            child.disagreements, child.repairs = record.disagreements, list(record.repairs)
            child.injection_sources = list(record.injection_sources)
        for target, request in [(record, first), *zip(children, others, strict=True)]:
            self._after_intake(target, request)
        return children

    def _after_intake(self, record: Record, request: ChangeRequest) -> None:
        record.request = request
        if request.missing:
            record.risk = clarify_result()
            self._move(record, State.CLARIFYING, intent=request.intent, missing=request.missing)
            self._send(record, request.clarifying_question or FALLBACK_QUESTION)
            return
        self._move(
            record,
            State.PLANNED,
            intent=request.intent,
            entities=request.entities,
            disagreements=record.disagreements,
            injection=record.injection_sources,
        )
        self._plan(record)

    def _plan(self, record: Record) -> None:
        """Context + planner + risk, while Planned. Then stage, or stop for staff."""
        if record.founder_rejections >= MAX_REWORK:
            self._escalate(record, f"founder asked for changes {record.founder_rejections} times")
            return
        try:
            targets = self.context.resolve(record.request, record.text, record.cr_id)
            plan, planner_repaired = self.planner.run(record.request, targets, constraints=record.constraints)
        except AGENT_FAILURES as exc:
            self._escalate(record, f"planning failed: {exc}")
            return
        record.repairs = [r for r in record.repairs if r == "intake"]
        record.repairs += (["context"] if targets.repaired else []) + (["planner"] if planner_repaired else [])
        sources = [s for s in record.injection_sources if s in ("intake", "detector")]
        sources += (["context"] if targets.injection_suspected else []) + (
            ["planner"] if plan.injection_suspected else []
        )
        record.injection_sources = sources
        record.targets, record.plan = targets, plan
        record.risk = assess(
            RiskInputs(
                request=record.request,
                plan=plan,
                live_settings=targets.live_settings,
                request_number=record.request_number,
                disagreements=record.disagreements,
                repairs=record.repairs,
                injection_sources=sources,
                ambiguous=targets.ambiguous,
            ),
            self.catalog,
        )
        self._note(
            record,
            "planned",
            tier=record.risk.tier,
            ops=[{k: v for k, v in to_dict(op).items() if v is not None} for op in plan.ops],
            risk=record.risk.score,
            reasons=record.risk.reasons,
            route=record.risk.route,
        )
        if record.risk.route == AGENCY_REVIEW:
            self._escalate(record, f"risk {record.risk.score}: {', '.join(record.risk.reasons)}")
        else:
            self._stage(record, actor=BOT)

    def _stage(self, record: Record, *, actor: str) -> None:
        """Compile against a fresh live read and stage in WordPress (Planned/AgencyReview -> Staged)."""
        try:
            compiled = compile_plan(record.plan, self.catalog, self.wp.get_settings(), self.wp)
            staged = self.wp.stage_changeset(record.cr_id, compiled.ops)
        except (CompileError, InvalidChangeset, Conflict, HashMismatch) as exc:
            reason = ("needs the agency team: " if isinstance(exc, NeedsHuman) else "could not stage: ") + str(exc)
            if record.state is State.PLANNED:
                self._escalate(record, reason)
                return
            self._note(record, "stage_failed", actor=actor, reason=reason)
            raise CommandRejected(reason) from exc
        record.changeset = staged
        self._move(record, State.STAGED, actor=actor, changeset=staged.id, sha256=staged.sha256, ops=staged.ops)
        self._qa(record)

    def _qa(self, record: Record) -> None:
        self._move(record, State.QA)
        ops = record.changeset.ops
        checks, excerpt = preview_checks(
            self.wp, record.changeset.preview_url, ops, self.catalog, self._today(), self._post_urls(record)
        )
        try:
            judged, repaired = self.judge.run(
                text=record.text, request=record.request, ops=ops, checks=checks, excerpt=excerpt
            )
        except AGENT_FAILURES as exc:
            self._escalate(record, f"QA judge failed: {exc}")
            return
        if repaired:
            record.repairs.append("qa")
        passed = all(check.passed for check in checks) and judged["overall"] == "PASS"
        record.verdict = Verdict(
            overall="PASS" if passed else "FAIL",
            checks=checks,
            criteria={name: Criterion(**value) for name, value in judged["criteria"].items()},
            fix_hint=judged["fix_hint"],
            injection_suspected=judged["injection_suspected"],
        )
        if judged["injection_suspected"]:
            self._escalate(record, "QA judge flagged instructions inside the rendered page")
        elif passed:
            self._offer_preview(record)
        elif record.qa_retries < MAX_REWORK:
            record.qa_retries += 1
            failed = [c.detail for c in checks if not c.passed]
            hint = judged["fix_hint"] or "; ".join(failed) or "QA failed"
            record.constraints.append(f"QA: {hint}")
            self._move(record, State.PLANNED, reason="qa_failed", retry=record.qa_retries, hint=hint)
            self._plan(record)
        else:
            self._escalate(record, f"QA failed after {MAX_REWORK} retries")

    def _offer_preview(self, record: Record) -> None:
        changeset = record.changeset
        read_back = read_back_values(changeset.ops, self.catalog)
        try:
            slots, _ = self.notifier.run(self._summary(record), read_back)
        except AGENT_FAILURES as exc:
            slots = fallback_slots(read_back)
            self._note(record, "notifier_fallback", reason=str(exc))
        jti = secrets.token_hex(16)
        token = approval.mint(
            self._secrets.approval,
            cs_id=changeset.id,
            cs_sha256=changeset.sha256,
            sub=self.tenant.approver_id,
            now=unix(self.clock),
            ttl_seconds=PREVIEW_TIMEOUT_SECONDS,
            jti=jti,
        )
        message = render_founder_message(
            slots,
            preview_url=changeset.preview_url,
            approve_url=f"{self.tenant.gateway_url}/approve/{record.cr_id}?token={token}",
            change_url=f"{self.tenant.gateway_url}/change/{record.cr_id}",
        )
        record.approval_jti = jti
        record.founder_message = message.replace(token, "<approval-token>")  # bearer tokens are never stored
        self._move(record, State.FOUNDER_PREVIEW, changeset=changeset.id, expires_at=changeset.expires_at)
        self._send(record, message, token)

    def _smoke_test(self, record: Record) -> None:
        checks = smoke_checks(self.wp, record.changeset.ops, self.catalog, self._today(), self._post_urls(record))
        detail = to_dict(checks)
        if all(check.passed for check in checks):
            record.live_at = unix(self.clock)
            self._move(record, State.LIVE, checks=detail)
            return
        try:
            self.wp.rollback(record.changeset.id)
        except WordPressError as exc:
            self._escalate(record, f"smoke test failed and automatic rollback failed: {exc}")
            return
        self._move(record, State.ROLLED_BACK, reason="smoke test failed", checks=detail)

    def _escalate(self, record: Record, reason: str) -> None:
        record.escalation = reason
        self._move(record, State.AGENCY_REVIEW, reason=reason)

    # --- helpers ---------------------------------------------------------------------------------------

    def _summary(self, record: Record) -> dict[str, Any]:
        changes, pages = [], []
        for op in record.changeset.ops:
            if op["op"] == "set_setting":
                setting = self.catalog.settings[op["key"]]
                before, after = (
                    (theme.price(op["from"], setting.default), theme.price(op["to"], setting.default))
                    if setting.type == "decimal"
                    else (op["from"], op["to"])
                )
                changes.append({"what": setting.label, "before": before, "after": after})
                pages += [place.split(":")[0] for place in setting.renders_on]
            elif op["op"] == "set_post_meta":
                title = next(
                    (t.title for t in record.targets.content if t.post_id == op["post_id"]), str(op["post_id"])
                )
                changes.append(
                    {"what": f"search-result description of {title}", "before": op["from"], "after": op["to"]}
                )
                pages.append(title)
        return {
            "request": record.request.intent,
            "changes": changes,
            "pages": sorted(set(pages)),
            "side_effects": [to_dict(effect) for effect in record.plan.side_effects],
        }

    def _post_urls(self, record: Record) -> dict[int, str]:
        return {target.post_id: target.url for target in (record.targets.content if record.targets else [])}

    def _today(self) -> date:
        return self.tenant.local_now(self.clock).date()

    def _require(self, cr_id: str, state: State) -> Record:
        record = self.store.get(cr_id)
        if record.state is not state:
            raise CommandRejected(f"{cr_id} is {record.state.value}, not {state.value}")
        return record

    def _move(self, record: Record, target: State, *, actor: str = BOT, **detail: Any) -> None:
        source = record.state
        self.store.transition(record, target, actor=actor, at=unix(self.clock), detail=detail)
        self._emit(record, source, actor, detail)

    def _note(self, record: Record, action: str, *, actor: str = BOT, **detail: Any) -> None:
        self.store.checkpoint(record, actor=actor, action=action, at=unix(self.clock), detail=detail)

    def _emit(self, record: Record, source: State | None, actor: str, detail: dict[str, Any]) -> None:
        if self._projector:
            self._projector.project(record)
        if self._on_event:
            self._on_event(TransitionEvent(record.cr_id, source, record.state, actor, detail))

    def _send(self, record: Record, text: str, token: str | None = None) -> None:
        self.outbox.append(FounderMessage(record.cr_id, text, token))

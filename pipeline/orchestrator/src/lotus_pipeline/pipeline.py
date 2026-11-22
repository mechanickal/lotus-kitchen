"""The orchestrator: drives each change request through the lifecycle in README section 2.4.

Agents only propose; everything that changes state here is deterministic:
compile, score, stage, check, mint approval, publish, smoke test, roll back.
Each node ends in a persisted transition, and the run stops at the three human
waits (Clarifying, AgencyReview, FounderPreview). A later founder or staff
action resumes from the stored record, which is how LangGraph's interrupt()
plus a Postgres checkpointer behave in production (see the package README).

Every agent call is recorded in the audit (agent, prompt version, hashed model
id, tokens). The site is re-read before staging: if a target moved since the
plan (or the staff review) was made, the request is re-planned and re-scored
instead of staging a change nobody looked at.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import approval, paths, theme
from .agents import ContextAgent, IntakeAgent, NotifierAgent, PlannerAgent, QAJudge, render_founder_message
from .agents.intake import FALLBACK_QUESTION
from .agents.intake import SAMPLES as INTAKE_SAMPLES
from .agents.notifier import fallback_slots, read_back_values, spoken_date
from .agents.qa import criteria_pass
from .catalog import Catalog
from .checks import preview_checks, smoke_checks
from .compiler import CompileError, NeedsHuman, compile_plan
from .config import Clock, Secrets, Tenant, unix
from .llm import MeteredProvider, Provider, ProviderRefusal
from .models import AgentOutputError, ChangeRequest, CheckResult, Criterion, Verdict, to_dict
from .prompts import PromptError, PromptLibrary
from .retrieval import EpisodicMemory, Example, load_inventory
from .risk import AGENCY_REVIEW, RiskInputs, assess, clarify_result, detect_injection
from .state import MAX_REWORK, CommandRejected, Record, State, Store, can_transition
from .trello import COMMAND_TARGET, Projector
from .wp_client import Busy, Conflict, HashMismatch, InvalidChangeset, TransportError, WordPressClient, WordPressError

PREVIEW_TIMEOUT_SECONDS = 7 * 24 * 3600
UNDO_WINDOW_SECONDS = 30 * 24 * 3600
PUBLISH_RECONCILE_SECONDS = 5 * 60  # a publish with no answer by then is looked up on the site
PUBLISH_GIVE_UP_SECONDS = 3600  # ...and handed to staff if its outcome is still unknown
BUSY_RETRY_DELAYS = (2.0, 5.0)  # WordPress answered lotus_busy: nothing applied, the token is still unspent
SMOKE_RETRY_DELAYS = (2.0, 5.0)  # a page cache may serve the old page for a moment after publish
APPROVAL_PLACEHOLDER = "<approval-token>"
BOT = "lotus_bot"
AGENT_FAILURES = (AgentOutputError, ProviderRefusal, PromptError)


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
        brand_kit: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        fast: bool = False,
    ):
        prompts = prompts or PromptLibrary()
        # Fast mode (for small local models): one intake sample instead of a three-sample vote, and
        # Tier 0 settings changes are judged by the deterministic preview checks alone.
        self.fast = fast
        if catalog.tenant and catalog.tenant != tenant.tenant_id:
            raise ValueError(f"catalog belongs to tenant {catalog.tenant!r}, not {tenant.tenant_id!r}")
        self.wp = wp
        self.catalog = catalog
        self.tenant = tenant
        self.clock = clock
        self.outbox: list[FounderMessage] = []
        # A shared Store is narrowed to this tenant: every read and write below is scoped to it.
        self.store = store.for_tenant(tenant.tenant_id)
        self.memory = memory or EpisodicMemory.from_seed(tenant=tenant.tenant_id)
        self._secrets = secrets_
        self._projector = projector
        self._on_event = on_event
        self._sleep = sleep
        self._provider = MeteredProvider(provider)
        brand_kit = (
            brand_kit
            if brand_kit is not None
            else Path(paths.brand_voice_path(tenant.tenant_id)).read_text(encoding="utf-8")
        )
        self.intake = IntakeAgent(
            self._provider, prompts, catalog, self.memory, tenant, clock, samples=1 if fast else INTAKE_SAMPLES
        )
        self.context = ContextAgent(
            self._provider, prompts, catalog, inventory or load_inventory(tenant=tenant.tenant_id), wp, tenant
        )
        self.planner = PlannerAgent(self._provider, prompts, catalog, tenant)
        self.judge = QAJudge(self._provider, prompts, tenant, brand_kit)
        self.notifier = NotifierAgent(self._provider, prompts, tenant)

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
                token,
                self._secrets.approval,
                tid=self.tenant.tenant_id,
                aud=self.tenant.site_id,
                cs_id=record.changeset.id,
                cs_sha256=record.changeset.sha256,
                now=now,
            )
        except approval.ApprovalError as exc:
            self._note(record, "approval_rejected", actor="founder", reason=str(exc))
            raise
        if not self.store.consume_approval(claims.jti, claims.exp, now):
            self._note(record, "approval_rejected", actor="founder", reason="replayed token")
            raise approval.ApprovalReplay("approval token already used")

        actor = f"founder:{claims.sub}"
        record.publish_started_at = now
        self._move(record, State.PUBLISHING, actor=actor, changeset=record.changeset.id, sha256=record.changeset.sha256)
        self._publish(record, token)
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
        try:
            self.wp.rollback(record.changeset.id)
        except Conflict as exc:
            self._note(record, "undo_refused", actor=actor, reason=str(exc))
            raise CommandRejected(
                "the site changed after this update went live, so undoing it would also undo that change; "
                "ask the agency team"
            ) from exc
        self._move(record, State.ROLLED_BACK, actor=actor, reason="undo")
        return record

    # --- staff (Trello commands) ---------------------------------------------------------------

    def staff_command(
        self, cr_id: str, action: str, member_id: str, note: str | None = None, issued_at: int | None = None
    ) -> Record:
        """`issued_at` is when staff acted (the Trello action's date): an approval given before the
        current plan reached review approved a different plan, so it is refused."""
        if member_id not in self.tenant.staff_member_ids:
            raise CommandRejected(f"{member_id!r} is not on the staff list")
        if action not in COMMAND_TARGET:
            raise CommandRejected(f"unknown command {action!r}")
        record = self.store.get(cr_id)
        if not can_transition(record.state, COMMAND_TARGET[action]):
            raise CommandRejected(f"{action} is not allowed from {record.state.value}")
        if issued_at is not None and record.review_since is not None and issued_at < record.review_since:
            raise CommandRejected(f"{action} was given before the current plan reached review; review it again")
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
        """Run periodically: expires unanswered previews and settles publishes whose outcome is unknown.
        Returns the records it moved."""
        now = unix(self.clock)
        moved = []
        for record in self.store.in_state(State.FOUNDER_PREVIEW):
            if now - record.updated_at > PREVIEW_TIMEOUT_SECONDS:
                self._move(record, State.EXPIRED, reason="no answer for 7 days")
                moved.append(record)
        for record in self.store.in_state(State.PUBLISHING):
            started = record.publish_started_at or record.updated_at
            if now - started <= PUBLISH_RECONCILE_SECONDS:
                continue
            self._reconcile_publish(record, "the publish call did not finish")
            if record.state is State.PUBLISHING and now - started > PUBLISH_GIVE_UP_SECONDS:
                self._escalate(record, "publish outcome still unknown after an hour; check the site")
            if record.state is not State.PUBLISHING:
                moved.append(record)
        return moved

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
            result = self.intake.run(record.text, source=record.source, cr_id=record.cr_id)
        except AGENT_FAILURES as exc:
            self._move(record, State.CLARIFYING, question=FALLBACK_QUESTION, reason=str(exc), calls=self._calls())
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
        record.split_message = bool(children)
        for child in children:
            child.disagreements, child.repairs = record.disagreements, list(record.repairs)
            child.injection_sources = list(record.injection_sources)
            child.split_message = True
        for target, request in [(record, first), *zip(children, others, strict=True)]:
            self._after_intake(target, request)
        return children

    def _after_intake(self, record: Record, request: ChangeRequest) -> None:
        record.request = request
        calls = self._calls()
        if request.missing:
            record.risk = clarify_result()
            self._move(record, State.CLARIFYING, intent=request.intent, missing=request.missing, calls=calls)
            self._send(record, request.clarifying_question or FALLBACK_QUESTION)
            return
        self._move(
            record,
            State.PLANNED,
            intent=request.intent,
            entities=request.entities,
            disagreements=record.disagreements,
            injection=record.injection_sources,
            calls=calls,
        )
        self._plan(record)

    def _plan(self, record: Record, *, replan_on_drift: bool = True) -> None:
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
        # Retrieved post text reaches the planner, so it is scanned like the founder's text.
        if any(detect_injection(target.excerpt) for target in targets.content):
            sources.append("detector:content")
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
            calls=self._calls(),
        )
        if record.risk.route == AGENCY_REVIEW:
            self._escalate(record, f"risk {record.risk.score}: {', '.join(record.risk.reasons)}")
        else:
            self._stage(record, actor=BOT, replan_on_drift=replan_on_drift)

    def _stage(self, record: Record, *, actor: str, replan_on_drift: bool = True) -> None:
        """Compile against a fresh live read and stage in WordPress (Planned/AgencyReview -> Staged).

        The live read must match what the plan was built on (and what staff reviewed). If a target
        moved, the request is re-planned and re-scored rather than staging an unreviewed change."""
        live = self.wp.get_settings()
        drift = self._drift(record, live)
        if drift:
            reason = "the site changed since the plan was made: " + ", ".join(drift)
            if record.state is State.AGENCY_REVIEW:
                self._move(record, State.PLANNED, actor=actor, reason=reason)
                self._plan(record)
            elif replan_on_drift:
                self._note(record, "replanning", reason=reason)
                self._plan(record, replan_on_drift=False)
            else:
                self._escalate(record, reason)
            return
        try:
            compiled = compile_plan(record.plan, self.catalog, live, self.wp)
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
        checks, evidence = preview_checks(
            self.wp, record.changeset.preview_url, ops, self.catalog, self._today(), self._post_urls(record)
        )
        if any(detect_injection(page.after) for page in evidence.pages):
            self._escalate(record, "the rendered preview contains text that tries to instruct the agents")
            return
        # A message split into several requests: each judge sees only the part its changeset carries out.
        asked = " / ".join(record.request.quotes) if record.split_message and record.request.quotes else record.text
        try:
            if self.fast and record.risk is not None and record.risk.tier == 0:
                judged, repaired = _checks_only_verdict(checks), False
            else:
                judged, repaired = self.judge.run(
                    text=asked, request=record.request, ops=ops, checks=checks, evidence=evidence
                )
        except AGENT_FAILURES as exc:
            self._escalate(record, f"QA judge failed: {exc}")
            return
        if repaired:
            record.repairs.append("qa")
        passed = all(check.passed for check in checks) and criteria_pass(judged)
        record.verdict = Verdict(
            overall="PASS" if passed else "FAIL",
            checks=checks,
            criteria={name: Criterion(**value) for name, value in judged["criteria"].items()},
            fix_hint=judged["fix_hint"],
            injection_suspected=judged["injection_suspected"],
        )
        self._note(record, "qa_verdict", verdict=record.verdict.overall, calls=self._calls())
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
        summary = self._summary(record)
        read_back = read_back_values(changeset.ops, self.catalog, self._today())
        try:
            slots, _ = self.notifier.run(summary, read_back)
        except AGENT_FAILURES as exc:
            slots = fallback_slots(read_back)
            self._note(record, "notifier_fallback", reason=str(exc))
        token = self._mint_approval(record)
        message = render_founder_message(
            slots,
            changes=[f"{change['what']}: {change['before']} → {change['after']}" for change in summary["changes"]],
            preview_url=changeset.preview_url,
            approve_url=f"{self.tenant.gateway_url}/approve/{record.cr_id}?token={token}",
            change_url=f"{self.tenant.gateway_url}/change/{record.cr_id}",
        )
        record.founder_message = message.replace(token, APPROVAL_PLACEHOLDER)  # bearer tokens are never stored
        self._move(
            record, State.FOUNDER_PREVIEW, changeset=changeset.id, expires_at=changeset.expires_at, calls=self._calls()
        )
        self._send(record, message, token)

    def _mint_approval(self, record: Record) -> str:
        """A single-use approval bound to this changeset; only its jti is stored."""
        record.approval_jti = secrets.token_hex(16)
        return approval.mint(
            self._secrets.approval,
            tid=self.tenant.tenant_id,
            aud=self.tenant.site_id,
            cs_id=record.changeset.id,
            cs_sha256=record.changeset.sha256,
            sub=self.tenant.approver_id,
            now=unix(self.clock),
            ttl_seconds=PREVIEW_TIMEOUT_SECONDS,
            jti=record.approval_jti,
        )

    def _publish(self, record: Record, token: str) -> None:
        """Publish with the founder's token (Publishing -> Live, or back when nothing was applied)."""
        for delay in (*BUSY_RETRY_DELAYS, None):
            try:
                self.wp.publish(record.changeset.id, token)
                break
            except Busy:
                if delay is None:
                    self._reoffer(record, "Your website was busy, so nothing was published yet.")
                    return
                self._sleep(delay)  # WordPress spends the token only once it applies, so a retry is safe
            except Conflict as exc:
                if exc.code == "lotus_conflict":
                    self._move(record, State.PLANNED, reason="the site changed since the preview; nothing was applied")
                    self._plan(record)
                elif exc.code == "lotus_preview_expired":
                    self._move(record, State.PLANNED, reason="the preview expired before approval; staging a new one")
                    self._stage(record, actor=BOT)
                else:
                    self._escalate(record, f"publish refused: {exc}")
                return
            except TransportError as exc:
                self._reconcile_publish(record, str(exc))
                return
            except WordPressError as exc:
                self._escalate(record, f"publish refused: {exc}")
                return
        self._smoke_test(record)

    def _reconcile_publish(self, record: Record, reason: str) -> None:
        """The publish call's outcome is unknown (network error, lost response): ask WordPress."""
        try:
            status = self.wp.get_changeset(record.changeset.id)["status"]
        except WordPressError as exc:
            self._note(record, "publish_outcome_unknown", reason=f"{reason}; status check failed: {exc}")
            return
        if status == "published":
            self._smoke_test(record)
        elif status == "staged":
            self._reoffer(record, "We could not reach your website, so nothing was published yet.")
        elif status == "publishing":
            self._note(record, "publish_outcome_unknown", reason=f"{reason}; WordPress is still publishing")
        else:
            self._escalate(record, f"publish ended as {status!r} on the site ({reason})")

    def _reoffer(self, record: Record, reason: str) -> None:
        """Nothing was applied: the same preview goes back to the founder with a fresh approval link."""
        token = self._mint_approval(record)
        self._move(record, State.FOUNDER_PREVIEW, reason=reason)
        self._send(
            record,
            f"{reason} Please approve again.\n" + record.founder_message.replace(APPROVAL_PLACEHOLDER, token),
            token,
        )

    def _smoke_test(self, record: Record) -> None:
        checks = smoke_checks(self.wp, record.changeset.ops, self.catalog, self._today(), self._post_urls(record))
        for delay in SMOKE_RETRY_DELAYS:
            if all(check.passed for check in checks):
                break
            self._sleep(delay)
            checks = smoke_checks(self.wp, record.changeset.ops, self.catalog, self._today(), self._post_urls(record))
        detail = to_dict(checks)
        if all(check.passed for check in checks):
            record.live_at = unix(self.clock)
            self._move(record, State.LIVE, checks=detail)
            self._remember(record)
            return
        passed = {check.id: check.passed for check in checks}
        reason = "smoke test failed"
        if passed.get("S2_values_stored") and not passed.get("S3_change_rendered"):
            reason += (
                ": the new values are stored but the page still shows the old ones (a page cache without a purge hook?)"
            )
        try:
            self.wp.rollback(record.changeset.id)
        except WordPressError as exc:
            self._escalate(record, f"{reason}, and the automatic rollback failed: {exc}")
            return
        self._move(record, State.ROLLED_BACK, reason=reason, checks=detail)

    def _remember(self, record: Record) -> None:
        """A request that went live becomes a few-shot example for future intake."""
        if record.split_message:
            return  # the message holds several requests; one of them alone would be an incomplete example
        sent = datetime.fromtimestamp(record.created_at, self.tenant.tz).isoformat()
        output = {"requests": [to_dict(record.request)], "injection_suspected": False}
        try:
            self.memory.add(Example(record.cr_id, record.text, output, sent))
        except ValueError as exc:
            self._note(record, "not_remembered", reason=str(exc))

    def _escalate(self, record: Record, reason: str) -> None:
        record.escalation = reason
        record.review_since = unix(self.clock)
        self._move(record, State.AGENCY_REVIEW, reason=reason)

    def _drift(self, record: Record, live: dict[str, str]) -> list[str]:
        """Targets whose live value moved since the plan was built from them."""
        planned = record.targets
        posts = {target.post_id: target for target in planned.content}
        drift = []
        for op in record.plan.ops:
            if op.op == "set_setting" and op.key in planned.live_settings:
                if live.get(op.key) != planned.live_settings[op.key]:
                    drift.append(op.key)
            elif op.op == "set_post_meta" and op.post_id in posts:
                if self.wp.post_state(op.post_id).meta_desc != posts[op.post_id].meta_desc:
                    drift.append(f"post {op.post_id} meta description")
        return drift

    def _calls(self) -> list[dict[str, Any]]:
        """Agent calls since the last audit entry: agent, prompt version, hashed model id, tokens."""
        return [to_dict(call) for call in self._provider.drain()]

    # --- helpers ---------------------------------------------------------------------------------------

    def _summary(self, record: Record) -> dict[str, Any]:
        """Every op of the changeset, in the founder's terms (also the code-rendered change list)."""
        changes, pages = [], []
        for op in record.changeset.ops:
            if op["op"] == "set_setting":
                setting = self.catalog.settings[op["key"]]
                before, after = (self._shown(setting, op["from"]), self._shown(setting, op["to"]))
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

    def _shown(self, setting: Any, value: str) -> str:
        if setting.type == "decimal":
            return theme.price(value, setting.default)
        if setting.type == "date" and value:
            return spoken_date(date.fromisoformat(value), self._today())
        return value or "(none)"

    def _post_urls(self, record: Record) -> dict[int, str]:
        """Post links from core REST, kept only when they are on the site (the client refuses others)."""
        targets = record.targets.content if record.targets else []
        return {target.post_id: target.url for target in targets if self.wp.on_site(target.url)}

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


def _checks_only_verdict(checks: list[CheckResult]) -> dict[str, Any]:
    """Fast-mode verdict for a Tier 0 settings change: the deterministic checks decide.

    D1 to D5 already prove the preview is reachable and private, shows the planned values, leaves the
    live site unchanged and changes no other text, which is what the judge's rubric checks for a
    typed settings write. Content and code changes always go to the LLM judge.
    """
    note = "fast mode: decided by the deterministic preview checks (Tier 0 settings change)"
    result = "PASS" if all(check.passed for check in checks) else "FAIL"
    criteria = {f"C{i}": {"result": result, "evidence": note} for i in range(1, 7)}
    return {"criteria": criteria, "overall": result, "fix_hint": None, "injection_suspected": False}

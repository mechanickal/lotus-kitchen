"""Plan -> lotus/v1 changeset. Deterministic, no LLM.

The planner's ops are a proposal. This module checks them against the closed
op vocabulary, the settings catalog, the request's intent and the context
agent's evidence, then builds contract ops whose "from" values come from a
fresh live read (RAG finds, live data decides) and hashes them exactly as
WordPress will. The pipeline checks that the live read still matches what the
plan was built on before it compiles (see Pipeline._stage).

upsert_post_blocks replaces a whole post, and the planner only ever sees a
short plain-text excerpt of it, so the orchestrator never stages one: such a
plan is held for the agency team until a block-scoped op exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from .blocks import BlockError, serialize_blocks
from .canonical import CanonicalError, changeset_sha256
from .catalog import Catalog, is_plain_text, survives_sanitize_text_field
from .intents import PLAN_SCOPE
from .models import ChangeRequest, Plan, PlanOp, Targets

STAGEABLE_OPS = ("set_setting", "set_post_meta")
OP_TIER = {
    "set_setting": 0,
    "set_post_meta": 1,
    "upsert_post_blocks": 1,
    "create_draft": 1,
    "set_featured_image": 1,
    "escalate": 2,
}
META_KEY = "lotus_meta_desc"
META_MAX_LENGTH = 155
MAX_OPS = 20


@dataclass(frozen=True)
class CompileIssue:
    op_index: int
    field: str
    reason: str

    def __str__(self) -> str:
        return f"ops[{self.op_index}].{self.field}: {self.reason}"


class CompileError(ValueError):
    def __init__(self, issues: list[CompileIssue]):
        super().__init__("; ".join(str(issue) for issue in issues))
        self.issues = issues


class NeedsHuman(CompileError):
    """The plan is legitimate but the orchestrator cannot stage it (Tier 2, or a Tier 1 op it does not stage)."""


@dataclass(frozen=True)
class PostState:
    meta_desc: str
    latest_revision: int


class PostReader(Protocol):
    def post_state(self, post_id: int) -> PostState: ...


@dataclass
class CompiledChangeset:
    ops: list[dict[str, Any]]
    sha256: str
    unchanged: list[int]  # plan op indexes dropped because they would not change anything


def plan_tier(plan: Plan) -> int:
    """The tier the ops actually need; the planner's own label is not trusted."""
    return max(OP_TIER[op.op] for op in plan.ops)


def validate_plan(plan: Plan, catalog: Catalog, targets: Targets, request: ChangeRequest) -> list[str]:
    """Semantic checks on a schema-valid plan. Messages go back to the planner for repair."""
    issues: list[str] = []
    for index, op in enumerate(plan.ops):
        issues.extend(str(issue) for issue in _op_issues(index, op, catalog, targets))
        issues.extend(str(issue) for issue in _scope_issues(index, op, request))
        issues.extend(str(issue) for issue in _price_issues(index, op, request))
    issues.extend(str(issue) for issue in _closure_issues(plan))
    needed = plan_tier(plan) if plan.ops else 0
    if plan.tier != needed:
        issues.append(f"tier: plan says {plan.tier} but its ops need tier {needed}")
    return issues


def compile_plan(plan: Plan, catalog: Catalog, live_settings: dict[str, str], posts: PostReader) -> CompiledChangeset:
    unsupported = [
        CompileIssue(index, "op", f"{op.op} is not staged by the orchestrator; the agency team makes this change")
        for index, op in enumerate(plan.ops)
        if op.op not in STAGEABLE_OPS
    ]
    if unsupported:
        raise NeedsHuman(unsupported)

    ops: list[dict[str, Any]] = []
    unchanged: list[int] = []
    issues: list[CompileIssue] = []
    for index, op in enumerate(plan.ops):
        try:
            compiled = _compile_op(index, op, catalog, live_settings, posts)
        except CompileError as exc:
            issues.extend(exc.issues)
            continue
        if compiled is None:
            unchanged.append(index)
        else:
            ops.append(compiled)
    if not issues and not ops:
        issues.append(CompileIssue(-1, "ops", "no_effective_change"))
    if len(ops) > MAX_OPS:
        issues.append(CompileIssue(-1, "ops", f"more than {MAX_OPS} ops"))
    if issues:
        raise CompileError(issues)
    try:
        digest = changeset_sha256(ops)
    except CanonicalError as exc:
        raise CompileError([CompileIssue(-1, "ops", str(exc))]) from exc
    return CompiledChangeset(ops=ops, sha256=digest, unchanged=unchanged)


def _compile_op(
    index: int, op: PlanOp, catalog: Catalog, live: dict[str, str], posts: PostReader
) -> dict[str, Any] | None:
    if op.op == "set_setting":
        reasons = catalog.validate(op.key or "", op.to)
        if reasons:
            raise CompileError([CompileIssue(index, "to", reason) for reason in reasons])
        if op.key not in live:
            raise CompileError([CompileIssue(index, "key", "not in live settings")])
        if live[op.key] == op.to:
            return None
        return {"op": "set_setting", "key": op.key, "from": live[op.key], "to": op.to}

    problems = _meta_issues(index, op)
    if problems:
        raise CompileError(problems)
    current = posts.post_state(op.post_id).meta_desc
    if current == op.to:
        return None
    return {"op": "set_post_meta", "post_id": op.post_id, "key": META_KEY, "from": current, "to": op.to}


def _scope_issues(index: int, op: PlanOp, request: ChangeRequest) -> list[CompileIssue]:
    """An op the request did not ask for (another setting, or another kind of change) is refused."""
    scope = PLAN_SCOPE[request.intent]
    if op.op == "escalate":
        return []
    if op.op not in scope.ops:
        return [CompileIssue(index, "op", f"{op.op} is not part of a {request.intent} request")]
    if op.op == "set_setting" and op.key not in scope.settings:
        return [CompileIssue(index, "key", f"{op.key} is not part of a {request.intent} request")]
    return []


def _with_hint(reason: str, setting: Any) -> str:
    """A reason code plus what a valid value looks like, for the planner's repair round.

    A bare "bad_format" told gemma3:4b nothing, and it repeated "12" for a setting that needs "12.00".
    The codes themselves stay as they are: the plugin contract shares them.
    """
    hints = {
        "bad_format": "write a number with exactly two decimals, e.g. 12.00" if setting.type == "decimal" else "",
        "out_of_range": f"allowed: {setting.minimum} to {setting.maximum}" if setting.type == "decimal" else "",
        "bad_date": "write the date as YYYY-MM-DD",
        "too_long": f"at most {setting.max_length} characters" if setting.max_length else "",
        "html_not_allowed": "plain text only, no < or >",
        "empty_not_allowed": "the value cannot be empty",
    }
    hint = hints.get(reason, "")
    return f"{reason} ({hint})" if hint else reason


def _price_issues(index: int, op: PlanOp, request: ChangeRequest) -> list[CompileIssue]:
    """A price change sets the promo and price intake read from the founder, not values of the planner's own.

    The risk router scores the plan's value, so a planner that wrote $13 for "brunch promo $1.40" (seen
    on qwen3:4b) also hid a 91% price cut from the >50% rule.
    """
    if request.intent != "update_promo_price" or op.op != "set_setting":
        return []
    if op.key not in PLAN_SCOPE[request.intent].settings:
        return []  # _scope_issues already refuses it
    issues = []
    promo, price = request.entities.get("promo"), request.entities.get("price")
    if promo in ("lunch", "brunch") and op.key != f"promo_{promo}":
        issues.append(CompileIssue(index, "key", f"the founder asked about the {promo} promo, not {op.key}"))
    try:
        same = price is not None and Decimal(str(op.to)) == Decimal(str(price))
    except (InvalidOperation, ValueError):
        same = False
    if price is not None and not same:
        issues.append(CompileIssue(index, "to", f"{op.to!r} is not the price the founder asked for ({price})"))
    return issues


def _closure_issues(plan: Plan) -> list[CompileIssue]:
    """A new closure notice must say its last day ("" for none): a date left from an older notice would hide it."""
    keys = {op.key for op in plan.ops if op.op == "set_setting"}
    return [
        CompileIssue(
            index, "ops", 'a new closure notice needs a closure_until op in the same plan ("" for no end date)'
        )
        for index, op in enumerate(plan.ops)
        if op.op == "set_setting" and op.key == "closure" and (op.to or "").strip() and "closure_until" not in keys
    ]


def _meta_issues(index: int, op: PlanOp) -> list[CompileIssue]:
    issues = []
    if op.key != META_KEY:
        issues.append(CompileIssue(index, "key", f"only {META_KEY} is writable"))
    if not isinstance(op.to, str) or not op.to.strip():
        issues.append(CompileIssue(index, "to", "empty_not_allowed"))
    elif len(op.to) > META_MAX_LENGTH:
        issues.append(CompileIssue(index, "to", f"too_long ({len(op.to)} > {META_MAX_LENGTH})"))
    elif not is_plain_text(op.to):
        issues.append(CompileIssue(index, "to", "html_not_allowed"))
    elif not survives_sanitize_text_field(op.to):
        issues.append(CompileIssue(index, "to", "not_stored_verbatim (no edge or repeated spaces, no %xx)"))
    return issues


def _op_issues(index: int, op: PlanOp, catalog: Catalog, targets: Targets) -> list[CompileIssue]:
    issues: list[CompileIssue] = []
    if not op.evidence:
        issues.append(CompileIssue(index, "evidence", "every op needs evidence ids (no evidence, no op)"))
    if op.op == "set_setting":
        if not catalog.live(op.key or ""):
            return issues + [CompileIssue(index, "key", f"{op.key!r} is not a live catalog setting")]
        setting = catalog.live(op.key or "")
        issues += [CompileIssue(index, "to", _with_hint(reason, setting)) for reason in catalog.validate(op.key, op.to)]
        # Cite-or-abstain: the setting must be one retrieval found, not just one the planner names.
        if op.key not in {target.key for target in targets.settings}:
            issues.append(CompileIssue(index, "key", f"{op.key} was not found by the context agent"))
        elif f"settings:{op.key}" not in op.evidence:
            issues.append(CompileIssue(index, "evidence", f"must cite settings:{op.key}"))
    elif op.op in ("set_post_meta", "upsert_post_blocks", "set_featured_image"):
        if op.post_id not in targets.content_ids():
            issues.append(CompileIssue(index, "post_id", f"{op.post_id} was not found by the context agent"))
        elif f"post:{op.post_id}" not in op.evidence:
            issues.append(CompileIssue(index, "evidence", f"must cite post:{op.post_id}"))
        if op.op == "set_post_meta":
            issues += _meta_issues(index, op)
        if op.op == "upsert_post_blocks":
            try:
                serialize_blocks(op.blocks or [])
            except BlockError as exc:
                issues.append(CompileIssue(index, "blocks", str(exc)))
    elif op.op == "create_draft":
        if not (op.title and op.title.strip()) or not (op.brief or op.blocks):
            issues.append(CompileIssue(index, "title", "a draft needs a title and a brief or blocks"))
    elif op.op == "escalate":
        if not (op.description and op.description.strip()):
            issues.append(CompileIssue(index, "description", "say what the agency team should do"))
    return issues

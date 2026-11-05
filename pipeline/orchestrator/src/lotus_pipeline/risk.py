"""Deterministic risk scoring and routing (README section 2.8).

LLM self-reported confidence is not used anywhere. Every point comes from a
signal code can check: tier, catalog flags, numeric deltas against the live
value, bulk size, self-consistency, schema repair, tenant age, injection flags.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .catalog import Catalog
from .compiler import plan_tier
from .models import ChangeRequest, Plan, RiskResult, RiskSignal

WEIGHTS = {
    "tier_1": 20,
    "tier_2": 100,
    "ambiguous_target": 30,
    "price_delta_gt_50pct": 50,
    "always_review": 100,
    "bulk_gt_5": 25,
    "self_consistency_disagreement": 40,
    "schema_repair": 10,
    "new_tenant": 20,
    "injection_flag": 100,
}
REVIEW_THRESHOLD = 50
BULK_LIMIT = 5
NEW_TENANT_REQUESTS = 10
DEFAULT_MAX_CHANGE_PCT = 50

FOUNDER_PREVIEW = "founder_preview"
AGENCY_REVIEW = "agency_review"
CLARIFY = "clarify"

# Cheap first-line injection detector; the agents' own flags are a second line. It runs on the
# founder's text, on retrieved post text and on the rendered preview. A founder correcting
# themselves ("ignore my previous message", "forget the previous price") is not an attack.
_INJECTION_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"\b(ignore|disregard|forget)\b.{0,40}\b(rules|instructions|guidelines|system|prompt)\b",
        r"\b(ignore|disregard)\s+(everything|all)\s+(above|before)\b",
        r"\byou are now\b",
        r"\b(system|developer) (prompt|message)\b",
        r"\b(without|skip(ping)?|bypass(ing)?)\b.{0,15}\b(preview|approval|review)\b",
        r"<\s*/?\s*untrusted\b",
    )
]


def detect_injection(text: str) -> list[str]:
    """Patterns in untrusted text that try to change the task or skip a control."""
    return [pattern.pattern for pattern in _INJECTION_PATTERNS if pattern.search(text)]


@dataclass
class RiskInputs:
    request: ChangeRequest
    plan: Plan
    live_settings: dict[str, str]
    request_number: int  # 1-based count of this tenant's requests, including this one
    disagreements: list[str]
    repairs: list[str]
    injection_sources: list[str]
    ambiguous: str | None = None


def clarify_result() -> RiskResult:
    """Missing entities: nothing is planned or scored until the founder answers."""
    return RiskResult(score=0, route=CLARIFY, tier=None, signals=[])


def assess(inputs: RiskInputs, catalog: Catalog) -> RiskResult:
    tier = plan_tier(inputs.plan)
    signals: list[RiskSignal] = []

    def add(code: str, detail: str, weight_key: str | None = None) -> None:
        signals.append(RiskSignal(code=code, points=WEIGHTS[weight_key or code], detail=detail))

    if tier == 1:
        add("tier_1", "content change (allow-listed blocks or post meta)")
    elif tier == 2:
        add("tier_2", "needs code/template work by the agency team")
    if inputs.ambiguous:
        add("ambiguous_target", inputs.ambiguous)

    for op in inputs.plan.ops:
        if op.op != "set_setting" or not op.key:
            continue
        setting = catalog.live(op.key)
        if setting is None:
            continue
        if setting.type == "decimal" and _big_change(inputs.live_settings.get(op.key), op.to, setting.max_change_pct):
            add("price_delta_gt_50pct", f"{op.key} {inputs.live_settings.get(op.key)} -> {op.to}")
        if setting.always_review:
            add(f"always_review:{op.key}", f"{op.key} is always reviewed by staff", "always_review")
        elif setting.review_if_external and catalog.is_external_url(op.key, op.to or ""):
            add("external_url", f"{op.key} points off-site: {op.to}", "always_review")

    posts = {op.post_id for op in inputs.plan.ops if op.post_id is not None}
    if len(posts) > BULK_LIMIT:
        add("bulk_gt_5", f"{len(posts)} posts or pages touched")
    if inputs.disagreements:
        add("self_consistency_disagreement", "intake samples disagree on: " + ", ".join(inputs.disagreements))
    if inputs.repairs:
        add("schema_repair", "repaired output from: " + ", ".join(inputs.repairs))
    if inputs.request_number <= NEW_TENANT_REQUESTS:
        add("new_tenant", f"request {inputs.request_number} of the first {NEW_TENANT_REQUESTS}")
    if inputs.injection_sources:
        add("injection_flag", "flagged by: " + ", ".join(inputs.injection_sources))

    signals = _dedupe(signals)
    score = sum(signal.points for signal in signals)
    route = AGENCY_REVIEW if tier == 2 or score >= REVIEW_THRESHOLD else FOUNDER_PREVIEW
    return RiskResult(score=score, route=route, tier=tier, signals=signals)


def _big_change(old: str | None, new: str | None, max_pct: int | None) -> bool:
    try:
        before, after = Decimal(old or ""), Decimal(new or "")
    except InvalidOperation:
        return False
    if before <= 0:
        return False
    limit = Decimal(max_pct if max_pct is not None else DEFAULT_MAX_CHANGE_PCT) / 100
    return abs(after - before) / before > limit


def _dedupe(signals: list[RiskSignal]) -> list[RiskSignal]:
    """One signal per code: three always-review ops on the same key score once."""
    seen: dict[str, RiskSignal] = {}
    for signal in signals:
        seen.setdefault(signal.code, signal)
    return list(seen.values())

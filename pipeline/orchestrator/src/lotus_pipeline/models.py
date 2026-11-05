"""Typed contracts between agents and deterministic stages, plus validated LLM calls.

Every agent output is parsed as JSON, checked against its schema and an
optional semantic check, and gets exactly one repair attempt. A repaired
output is still accepted, but the caller adds +10 risk (README section 2.8).
"""

from __future__ import annotations

import json
import types
from collections.abc import Callable
from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum
from typing import Any, Union, get_args, get_origin, get_type_hints

from .llm import AgentCall, Provider
from .schema import api_shape, from_api_shape, validate

MAX_REPORTED_ERRORS = 10


# --- A0 Intake --------------------------------------------------------------


@dataclass
class ChangeRequest:
    intent: str
    entities: dict[str, Any] = field(default_factory=dict)
    quotes: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    clarifying_question: str | None = None


@dataclass
class IntakeResult:
    requests: list[ChangeRequest]
    injection_suspected: bool = False
    disagreements: list[str] = field(default_factory=list)
    repaired: bool = False


# --- A2 Context ---------------------------------------------------------------


@dataclass
class SettingTarget:
    key: str
    live_value: str
    rank: int
    cite: list[str]


@dataclass
class ContentTarget:
    post_id: int
    type: str
    title: str
    url: str
    excerpt: str
    meta_desc: str
    latest_revision: int
    cite: list[str]


@dataclass
class InventoryTarget:
    region_id: str
    path: str
    template: str
    tier: int
    text: str
    cite: list[str]


@dataclass
class Targets:
    queries: list[str]
    settings: list[SettingTarget] = field(default_factory=list)
    content: list[ContentTarget] = field(default_factory=list)
    hardcoded: list[InventoryTarget] = field(default_factory=list)
    live_settings: dict[str, str] = field(default_factory=dict)
    ambiguous: str | None = None
    injection_suspected: bool = False
    repaired: bool = False

    def content_ids(self) -> set[int]:
        return {target.post_id for target in self.content}


# --- A1 Planner ---------------------------------------------------------------


@dataclass
class PlanOp:
    op: str
    evidence: list[str] = field(default_factory=list)
    key: str | None = None
    from_: str | None = field(default=None, metadata={"json": "from"})
    to: str | None = None
    post_id: int | None = None
    base_rev: int | None = None
    title: str | None = None
    blocks: list[dict[str, Any]] | None = None
    brief: str | None = None
    description: str | None = None


@dataclass
class SideEffect:
    ref: str
    text: str
    suggestion: str


@dataclass
class Plan:
    tier: int
    ops: list[PlanOp]
    side_effects: list[SideEffect] = field(default_factory=list)
    constraints_applied: list[str] = field(default_factory=list)
    rationale: str = ""
    injection_suspected: bool = False


# --- Compiler / WordPress -----------------------------------------------------


@dataclass
class StagedChangeset:
    id: str
    sha256: str
    ops: list[dict[str, Any]]
    preview_url: str
    expires_at: int
    status: str = "staged"


# --- Risk ---------------------------------------------------------------------


@dataclass
class RiskSignal:
    code: str
    points: int
    detail: str


@dataclass
class RiskResult:
    score: int
    route: str  # founder_preview | agency_review | clarify
    tier: int | None
    signals: list[RiskSignal] = field(default_factory=list)

    @property
    def reasons(self) -> list[str]:
        return [signal.code for signal in self.signals]


# --- QA -----------------------------------------------------------------------


@dataclass
class CheckResult:
    id: str
    passed: bool
    detail: str


@dataclass
class Criterion:
    result: str
    evidence: str


@dataclass
class Verdict:
    overall: str
    checks: list[CheckResult] = field(default_factory=list)
    criteria: dict[str, Criterion] = field(default_factory=dict)
    fix_hint: str | None = None
    injection_suspected: bool = False

    @property
    def passed(self) -> bool:
        return self.overall == "PASS"


# --- A5 Notifier --------------------------------------------------------------


@dataclass
class NotifierSlots:
    headline: str
    where: str
    heads_up: str | None = None
    question: str | None = None


# --- (de)serialisation ----------------------------------------------------------


def to_dict(obj: Any) -> Any:
    """Dataclass -> JSON-ready dict, honouring `json` field-name overrides."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.metadata.get("json", f.name): to_dict(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, list):
        return [to_dict(item) for item in obj]
    if isinstance(obj, dict):
        return {key: to_dict(value) for key, value in obj.items()}
    return obj


def from_dict(cls: type, data: dict[str, Any]) -> Any:
    hints = get_type_hints(cls)
    kwargs = {}
    for f in fields(cls):
        name = f.metadata.get("json", f.name)
        if name in data:
            kwargs[f.name] = _build(hints[f.name], data[name])
    return cls(**kwargs)


def _build(tp: Any, value: Any) -> Any:
    if value is None:
        return None
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        inner = [arg for arg in get_args(tp) if arg is not type(None)]
        return _build(inner[0], value)
    if origin is list:
        return [_build(get_args(tp)[0], item) for item in value]
    if origin is dict:
        return {key: _build(get_args(tp)[1], item) for key, item in value.items()}
    if is_dataclass(tp):
        return from_dict(tp, value)
    if isinstance(tp, type) and issubclass(tp, Enum):
        return tp(value)
    return value


# --- validated LLM calls ----------------------------------------------------------


class AgentOutputError(RuntimeError):
    """The agent's output was still invalid after the single repair attempt."""

    def __init__(self, agent: str, errors: list[str]):
        super().__init__(f"{agent}: invalid output after repair: {'; '.join(errors[:3])}")
        self.agent = agent
        self.errors = errors


@dataclass
class StructuredResult:
    data: dict[str, Any]
    repaired: bool


SemanticCheck = Callable[[dict[str, Any]], list[str]]


def structured_call(
    provider: Provider,
    *,
    agent: str,
    system: str,
    user: str,
    schema: dict[str, Any],
    check: SemanticCheck | None = None,
    prompt_version: str = "",
    api_schema: dict[str, Any] | None = None,
    normalize: Callable[[Any], Any] | None = None,
) -> StructuredResult:
    """Call `agent`, validate its JSON, and allow exactly one repair round."""
    messages = [{"role": "user", "content": user}]
    errors: list[str] = []
    if api_schema is None:
        # Send the API-friendly shape and map its "does not apply" values back before validating.
        api_schema = api_shape(schema)
        agent_normalize = normalize
        normalize = (
            (lambda data: from_api_shape(data, schema))
            if agent_normalize is None
            else (lambda data: agent_normalize(from_api_shape(data, schema)))
        )
    for attempt in range(2):
        call = AgentCall(
            agent=agent,
            system=system,
            messages=list(messages),
            schema=schema,
            prompt_version=prompt_version,
            api_schema=api_schema,
        )
        raw = provider.complete(call).text
        data, errors = _parse(raw, schema, check, normalize)
        if not errors:
            return StructuredResult(data=data, repaired=attempt > 0)
        messages += [
            {"role": "assistant", "content": raw or "(empty)"},
            {"role": "user", "content": _repair_prompt(errors)},
        ]
    raise AgentOutputError(agent, errors)


def _parse(
    raw: str, schema: dict[str, Any], check: SemanticCheck | None, normalize: Callable[[Any], Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, [f"not valid JSON: {exc.msg} at position {exc.pos}"]
    if normalize is not None:
        data = normalize(data)
    errors = validate(data, schema)
    if not errors and check is not None:
        errors = check(data)
    return data, errors


def _repair_prompt(errors: list[str]) -> str:
    listed = "\n".join(f"- {error}" for error in errors[:MAX_REPORTED_ERRORS])
    return (
        f"Your previous reply failed validation:\n{listed}\nReply again with the complete, corrected JSON object only."
    )

"""A0 Intake: founder text -> ChangeRequest(s), with self-consistency voting.

Three independent samples are drawn and every structured entity is decided by
majority vote. Any non-unanimous vote is a disagreement (+40 risk); a vote
with no majority marks a required entity as missing, which triggers a
clarifying question instead of a guess.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from ..catalog import Catalog
from ..config import Clock, Tenant
from ..intents import INTENTS
from ..llm import Provider
from ..models import ChangeRequest, IntakeResult, structured_call
from ..prompts import PromptLibrary, spotlight
from ..retrieval import EpisodicMemory
from ..schema import INTAKE_SCHEMA

SAMPLES = 3
FEW_SHOTS = 4
FALLBACK_QUESTION = "Sorry, could you say a little more about what you would like to change?"
_DASHES = re.compile(r"\s*[‐-―-]\s*")


class IntakeAgent:
    def __init__(
        self,
        provider: Provider,
        prompts: PromptLibrary,
        catalog: Catalog,
        memory: EpisodicMemory,
        tenant: Tenant,
        clock: Clock,
    ):
        self._provider = provider
        self._prompts = prompts
        self._catalog = catalog
        self._memory = memory
        self._tenant = tenant
        self._clock = clock

    def run(self, text: str, *, source: str, cr_id: str, exclude_example: str | None = None) -> IntakeResult:
        system = self._prompts.render("a0-intake", self._prompt_context(text, exclude_example))
        user = spotlight(text, source, cr_id)
        samples, repaired = [], False
        for _ in range(SAMPLES):
            result = structured_call(
                self._provider, agent="intake", system=system, user=user, schema=INTAKE_SCHEMA, check=check_intake
            )
            samples.append(result.data)
            repaired |= result.repaired
        outcome = vote(samples)
        outcome.repaired = repaired
        return outcome

    def _prompt_context(self, text: str, exclude_example: str | None) -> dict[str, Any]:
        local = self._tenant.local_now(self._clock)
        examples = self._memory.nearest(text, FEW_SHOTS, exclude=exclude_example)
        return {
            "tenant": {"name": self._tenant.name, "currency": self._tenant.currency, "timezone": self._tenant.timezone},
            "now_local": local.strftime("%A %d %B %Y, %H:%M (%Y-%m-%d)"),
            "settings_catalog_compact": self._catalog.compact(),
            "few_shots": [
                {"input": example.input, "output_json": json.dumps(example.output, ensure_ascii=False)}
                for example in examples
            ],
        }


def check_intake(data: dict[str, Any]) -> list[str]:
    """Entity types and the missing/clarifying-question rule, per the intent catalog."""
    errors = []
    for index, request in enumerate(data["requests"]):
        where = f"requests[{index}]"
        spec = INTENTS[request["intent"]]
        entities = {name: value for name, value in request["entities"].items() if value is not None}
        for name, value in entities.items():
            if name not in spec:
                errors.append(f"{where}.entities.{name}: not an entity of {request['intent']}")
            elif not _entity_ok(spec[name].kind, spec[name].choices, value):
                errors.append(f"{where}.entities.{name}: {value!r} is not a valid {spec[name].kind}")
        for name, entity in spec.items():
            if entity.required and name not in entities and name not in request["missing"]:
                errors.append(f"{where}: required entity {name!r} is neither given nor listed in missing")
        if request["missing"] and not (request["clarifying_question"] or "").strip():
            errors.append(f"{where}: missing entities need a clarifying_question")
    return errors


def vote(samples: list[dict[str, Any]]) -> IntakeResult:
    disagreements: list[str] = []
    counts = Counter(len(sample["requests"]) for sample in samples)
    if len(counts) > 1:
        disagreements.append("number of requests")
    request_count = counts.most_common(1)[0][0]
    requests = []
    for index in range(request_count):
        items = [sample["requests"][index] for sample in samples if len(sample["requests"]) > index]
        requests.append(_vote_request(index, items, disagreements))
    injection = any(sample["injection_suspected"] for sample in samples)
    return IntakeResult(requests=requests, injection_suspected=injection, disagreements=disagreements)


def _vote_request(index: int, items: list[dict[str, Any]], disagreements: list[str]) -> ChangeRequest:
    intent, unanimous = _majority([item["intent"] for item in items], len(items))
    if not unanimous:
        disagreements.append(f"requests[{index}].intent")
    if intent is None:
        return ChangeRequest(intent="other", missing=["summary"], clarifying_question=FALLBACK_QUESTION)

    agreeing = [item for item in items if item["intent"] == intent]
    entities: dict[str, Any] = {}
    missing = {
        name
        for name in {m for item in agreeing for m in item["missing"]}
        if 2 * sum(name in item["missing"] for item in agreeing) > len(agreeing)
    }
    for name, spec in INTENTS[intent].items():
        values = [item["entities"].get(name) for item in agreeing]
        if not spec.voted:
            value = next((v for v in values if v is not None), None)
        else:
            value, unanimous = _majority(values, len(agreeing))
            if not unanimous:
                disagreements.append(name)
            if value is None and spec.required:
                missing.add(name)  # absent, or no majority: ask rather than guess
        if value is not None and name not in missing:
            entities[name] = value

    question = next((item["clarifying_question"] for item in agreeing if item.get("clarifying_question")), None)
    if missing and not question:
        question = FALLBACK_QUESTION
    return ChangeRequest(
        intent=intent,
        entities=entities,
        quotes=list(agreeing[0]["quotes"]),
        missing=sorted(missing),
        clarifying_question=question if missing else None,
    )


def _majority(values: list[Any], total: int) -> tuple[Any, bool]:
    """(winning original value or None, all samples agreed). Winner needs > half of `total`."""
    keys = [_normalise(value) for value in values]
    winner_key, votes = Counter(keys).most_common(1)[0]
    unanimous = votes == total and len(values) == total
    if 2 * votes <= total or winner_key is None:
        return None, unanimous
    return values[keys.index(winner_key)], unanimous


def _normalise(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return ("number", Decimal(str(value)).normalize())
    text = " ".join(str(value).casefold().split())
    return ("text", _DASHES.sub("-", text))


def _entity_ok(kind: str, choices: tuple[str, ...], value: Any) -> bool:
    if kind == "enum":
        return value in choices
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        if kind == "date":
            date.fromisoformat(value)
        elif kind == "datetime":
            datetime.fromisoformat(value)
    except ValueError:
        return False
    return True

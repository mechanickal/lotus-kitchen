"""A0 Intake: founder text -> ChangeRequest(s), with self-consistency voting.

Three independent samples are drawn and every structured entity is decided by
majority vote (see intents.py for how each entity votes). Any non-unanimous
vote is a disagreement (+40 risk); a vote with no majority marks a required
entity as missing, which triggers a clarifying question instead of a guess.
The samples come from the same prompt, so their agreement is a cheap
consistency check, not a calibrated confidence.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from ..catalog import Catalog
from ..config import Clock, Tenant
from ..intents import INTENTS, check_intake, intake_api_shape, normalize_intake
from ..llm import Provider
from ..models import ChangeRequest, IntakeResult, structured_call
from ..prompts import PromptLibrary, spotlight
from ..retrieval import EpisodicMemory
from ..schema import INTAKE_API_SCHEMA, INTAKE_SCHEMA

SAMPLES = 3
FEW_SHOTS = 4
FALLBACK_QUESTION = "Sorry, could you say a little more about what you would like to change?"
_DASHES = re.compile(r"\s*[‐-―-]\s*")
# Numbers and times in descriptive text: "11:30am", "11.30" and "11:30" all read 1130; "11:00" reads 11.
_FACT = re.compile(r"\d+(?:[:.]\d{2})?")


class IntakeAgent:
    def __init__(
        self,
        provider: Provider,
        prompts: PromptLibrary,
        catalog: Catalog,
        memory: EpisodicMemory,
        tenant: Tenant,
        clock: Clock,
        samples: int = SAMPLES,
    ):
        self._samples = samples
        self._provider = provider
        self._prompts = prompts
        self._catalog = catalog
        self._memory = memory
        self._tenant = tenant
        self._clock = clock

    def run(self, text: str, *, source: str, cr_id: str) -> IntakeResult:
        system = self._prompts.render("a0-intake", self._prompt_context(text))
        user = spotlight(text, source, cr_id)
        samples, repaired = [], False
        for _ in range(self._samples):
            result = structured_call(
                self._provider,
                agent="intake",
                system=system,
                user=user,
                schema=INTAKE_SCHEMA,
                api_schema=INTAKE_API_SCHEMA,
                normalize=normalize_intake,
                check=check_intake,
                prompt_version=self._prompts.version("a0-intake"),
            )
            samples.append(result.data)
            repaired |= result.repaired
        outcome = vote(samples)
        outcome.repaired = repaired
        return outcome

    def _prompt_context(self, text: str) -> dict[str, Any]:
        local = self._tenant.local_now(self._clock)
        examples = self._memory.nearest(text, FEW_SHOTS)
        return {
            "tenant": {"name": self._tenant.name, "currency": self._tenant.currency, "timezone": self._tenant.timezone},
            "now_local": local.strftime("%A %d %B %Y, %H:%M (%Y-%m-%d)"),
            "settings_catalog_compact": self._catalog.compact(),
            "few_shots": [
                # In the reply's own shape (INTAKE_API_SCHEMA), not the internal one the memory stores.
                {
                    "input": example.prompt_input(),
                    "output_json": json.dumps(intake_api_shape(example.output), ensure_ascii=False),
                }
                for example in examples
            ],
        }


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
        if spec.vote == "off":
            value = next((v for v in values if v is not None), None)
        else:
            value, unanimous = _majority(values, len(agreeing), _facts if spec.vote == "facts" else _normalise)
            if not unanimous:
                disagreements.append(name)
            if value is None and spec.vote == "facts" and None not in values:
                value = values[0]  # every sample described it; the differing numbers are already a disagreement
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


def _majority(values: list[Any], total: int, key: Callable[[Any], Any] | None = None) -> tuple[Any, bool]:
    """(winning original value or None, all samples agreed). Winner needs > half of `total`."""
    keys = [(key or _normalise)(value) for value in values]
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


def _facts(value: Any) -> Any:
    if value is None:
        return None
    numbers = (re.sub(r"[:.]", "", re.sub(r"[:.]00$", "", fact)) for fact in _FACT.findall(str(value)))
    return ("facts", tuple(numbers))

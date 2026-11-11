"""Intent catalog for A0 Intake (mirrors docs/ai-agency/prompts/a0-intake.md).

`vote` says how an entity takes part in the self-consistency vote:

- "exact": enums, numbers, dates and short literal strings the founder quoted
  (a headline, a button label, a URL) must match across samples.
- "facts": descriptive strings (a promo note, opening hours, an address) are
  phrased differently by every sample, so only the numbers and times in them
  are voted on; the wording comes from a sample with the winning facts.
- "off": free text (a notice's wording, a post brief) is taken from a sample
  that agrees with the majority intent.

`PLAN_SCOPE` lists what a plan may change for each intent, so a plan cannot
carry an unrequested change past validation (one request, one kind of effect).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True)
class EntitySpec:
    kind: str  # enum | number | string | date | datetime
    required: bool = False
    choices: tuple[str, ...] = ()
    vote: str = "exact"  # exact | facts | off


_PROMO = EntitySpec("enum", required=True, choices=("lunch", "brunch"))

INTENTS: dict[str, dict[str, EntitySpec]] = {
    "update_promo_price": {
        "promo": _PROMO,
        "price": EntitySpec("number", required=True),
        "currency": EntitySpec("string", vote="off"),  # defaulted from the tenant, not decision-relevant
    },
    "update_promo_note": {"promo": _PROMO, "note": EntitySpec("string", required=True, vote="facts")},
    "update_hours": {
        "hours": EntitySpec("string", required=True, vote="facts"),
        "applies_from": EntitySpec("date"),
        "applies_until": EntitySpec("date"),
    },
    "set_closure_notice": {"message": EntitySpec("string", required=True, vote="off"), "until": EntitySpec("date")},
    "clear_closure_notice": {},
    "update_address": {"address": EntitySpec("string", required=True, vote="facts")},
    "update_hero": {"title": EntitySpec("string"), "subtitle": EntitySpec("string")},
    "update_cta": {"label": EntitySpec("string"), "url": EntitySpec("string")},
    "publish_post": {
        "topic": EntitySpec("string", required=True, vote="off"),
        "source_text": EntitySpec("string", required=True, vote="off"),
        "publish_at": EntitySpec("datetime"),
    },
    "update_meta_description": {
        "target": EntitySpec("string", required=True, vote="off"),
        "text": EntitySpec("string", vote="off"),
    },
    "fix_link": {
        "target": EntitySpec("string", required=True, vote="off"),
        "old": EntitySpec("string"),
        "new": EntitySpec("string"),
    },
    "replace_image": {
        "target": EntitySpec("string", required=True, vote="off"),
        "image_ref": EntitySpec("string", required=True),
    },
    "other": {"summary": EntitySpec("string", required=True, vote="off")},
}

INTENT_NAMES: tuple[str, ...] = tuple(INTENTS)
ENTITY_NAMES: tuple[str, ...] = tuple(sorted({name for spec in INTENTS.values() for name in spec}))


@dataclass(frozen=True)
class PlanScope:
    ops: frozenset[str]  # plan ops besides "escalate", which every intent may use
    settings: frozenset[str] = frozenset()  # catalog keys set_setting may change


_SETTING = frozenset({"set_setting"})
PLAN_SCOPE: dict[str, PlanScope] = {
    "update_promo_price": PlanScope(_SETTING, frozenset({"promo_lunch", "promo_brunch"})),
    "update_promo_note": PlanScope(_SETTING, frozenset({"promo_lunch_note", "promo_brunch_note"})),
    # Temporary hours are announced with the closure notice and its last day.
    "update_hours": PlanScope(_SETTING, frozenset({"hours", "closure", "closure_until"})),
    "set_closure_notice": PlanScope(_SETTING, frozenset({"closure", "closure_until"})),
    "clear_closure_notice": PlanScope(_SETTING, frozenset({"closure", "closure_until"})),
    "update_address": PlanScope(_SETTING, frozenset({"address"})),
    "update_hero": PlanScope(_SETTING, frozenset({"hero_title", "hero_sub"})),
    "update_cta": PlanScope(_SETTING, frozenset({"cta_label", "cta_url"})),
    "publish_post": PlanScope(frozenset({"create_draft"})),
    "update_meta_description": PlanScope(frozenset({"set_post_meta"})),
    "fix_link": PlanScope(frozenset({"upsert_post_blocks"})),
    "replace_image": PlanScope(frozenset({"set_featured_image", "upsert_post_blocks"})),
    "other": PlanScope(frozenset({"create_draft", "upsert_post_blocks"})),
}


_NUMBER_TEXT = re.compile(r"(?:S?\$|SGD)?\s*(\d{1,6}(?:,\d{3})*(?:\.\d+)?)")


def intake_api_shape(data: dict[str, Any]) -> dict[str, Any]:
    """The inverse of normalize_intake: an INTAKE_SCHEMA answer written the way the model must reply.

    Few-shot examples are shown in this shape. Shown as {"price": 16} while the schema demands
    [{"name": "price", "value": "16"}], small local models filled the pairs with "" or a format
    description instead of the founder's value.
    """

    def text(value: Any) -> str:
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return "" if value is None else str(value)

    return {
        **data,
        "requests": [
            {
                **request,
                "entities": [{"name": name, "value": text(value)} for name, value in request["entities"].items()],
                "clarifying_question": request.get("clarifying_question") or "",
            }
            for request in data["requests"]
        ],
    }


def normalize_intake(data: Any) -> Any:
    """Rebuild the INTAKE_SCHEMA shape from an INTAKE_API_SCHEMA answer; leave anything else alone.

    The API answer lists entities as {name, value} string pairs and uses "" for "no clarifying
    question". Pairs become an {name: value} object (blank values dropped), "" becomes None, and
    numeric entities sent as text ("12", "$9.90") become numbers. Text that is not a clean number
    is left as is, so check_intake reports it and the repair round asks again.
    """
    if not isinstance(data, dict) or not isinstance(data.get("requests"), list):
        return data
    for request in data["requests"]:
        if not isinstance(request, dict):
            continue
        pairs = request.get("entities")
        if isinstance(pairs, list) and all(isinstance(p, dict) and {"name", "value"} <= set(p) for p in pairs):
            request["entities"] = {
                p["name"]: p["value"] for p in pairs if not (isinstance(p["value"], str) and not p["value"].strip())
            }
        if request.get("clarifying_question") == "":
            request["clarifying_question"] = None
        given = request.get("entities")
        if (
            not request.get("clarifying_question")
            and isinstance(given, dict)
            and isinstance(request.get("missing"), list)
        ):
            # Listed as missing yet given a value, with no question to ask: a slip small models make.
            # The value stands (A5 reads it back to the founder); with a question, the model still asks.
            request["missing"] = [
                name
                for name in request["missing"]
                if given.get(name) is None or (isinstance(given[name], str) and not given[name].strip())
            ]
        if not isinstance(request.get("entities"), dict):
            continue
        spec = INTENTS.get(request.get("intent"), {})
        for name, value in request["entities"].items():
            if name in spec and spec[name].kind == "number" and isinstance(value, str):
                match = _NUMBER_TEXT.fullmatch(value.strip())
                if match:
                    number = float(match.group(1).replace(",", ""))
                    request["entities"][name] = int(number) if number.is_integer() else number
    return data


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

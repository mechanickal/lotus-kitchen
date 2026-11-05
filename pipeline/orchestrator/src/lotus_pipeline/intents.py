"""Intent catalog for A0 Intake (mirrors docs/ai-agency/prompts/a0-intake.md).

`voted` entities take part in the self-consistency vote. Free-text entities
(a notice's wording, a post brief) legitimately differ between samples, so the
orchestrator takes them from a sample that agrees with the majority instead.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EntitySpec:
    kind: str  # enum | number | string | date | datetime
    required: bool = False
    choices: tuple[str, ...] = ()
    voted: bool = True


_PROMO = EntitySpec("enum", required=True, choices=("lunch", "brunch"))

INTENTS: dict[str, dict[str, EntitySpec]] = {
    "update_promo_price": {
        "promo": _PROMO,
        "price": EntitySpec("number", required=True),
        "currency": EntitySpec("string", voted=False),  # defaulted from the tenant, not decision-relevant
    },
    "update_promo_note": {"promo": _PROMO, "note": EntitySpec("string", required=True)},
    "update_hours": {
        "hours": EntitySpec("string", required=True),
        "applies_from": EntitySpec("date"),
        "applies_until": EntitySpec("date"),
    },
    "set_closure_notice": {"message": EntitySpec("string", required=True, voted=False), "until": EntitySpec("date")},
    "clear_closure_notice": {},
    "update_address": {"address": EntitySpec("string", required=True)},
    "update_hero": {"title": EntitySpec("string"), "subtitle": EntitySpec("string")},
    "update_cta": {"label": EntitySpec("string"), "url": EntitySpec("string")},
    "publish_post": {
        "topic": EntitySpec("string", required=True, voted=False),
        "source_text": EntitySpec("string", required=True, voted=False),
        "publish_at": EntitySpec("datetime"),
    },
    "update_meta_description": {
        "target": EntitySpec("string", required=True),
        "text": EntitySpec("string", voted=False),
    },
    "fix_link": {
        "target": EntitySpec("string", required=True),
        "old": EntitySpec("string"),
        "new": EntitySpec("string"),
    },
    "replace_image": {"target": EntitySpec("string", required=True), "image_ref": EntitySpec("string", required=True)},
    "other": {"summary": EntitySpec("string", required=True, voted=False)},
}

INTENT_NAMES: tuple[str, ...] = tuple(INTENTS)
ENTITY_NAMES: tuple[str, ...] = tuple(sorted({name for spec in INTENTS.values() for name in spec}))

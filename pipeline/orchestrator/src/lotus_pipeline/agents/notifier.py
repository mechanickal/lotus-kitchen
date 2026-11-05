"""A5 Notifier: the model fills four text slots; code renders the change list, links and buttons.

The model never sees or writes the preview URL or the approval token, and it
does not decide what the founder is told changes: code lists every op of the
changeset (before -> after) under the model's prose. Slots are checked for
length, jargon, links/markup and read-back: every price, time, number and date
that will appear on the site must be repeated to the founder as a whole token
("$12" is not read back by "$120").
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .. import theme
from ..catalog import Catalog
from ..config import Tenant
from ..llm import Provider
from ..models import NotifierSlots, from_dict, structured_call
from ..prompts import PromptLibrary, Spotlit, spotlight
from ..schema import NOTIFIER_SCHEMA

MAX_HEADLINE_WORDS = 12
_JARGON = re.compile(r"\b(settings?|blocks?|changesets?|deploy\w*|staging)\b", re.I)
_REST = re.compile(r"\bREST\b")
_LINKISH = re.compile(r"https?://|www\.|<[a-z/!]", re.I)
_NUMBERISH = re.compile(r"\$?\d+(?:[.:]\d+)?(?:am|pm)?", re.I)


class NotifierAgent:
    def __init__(self, provider: Provider, prompts: PromptLibrary, tenant: Tenant):
        self._provider = provider
        self._prompts = prompts
        self._tenant = tenant

    def run(self, summary: dict[str, Any], read_back: list[str]) -> tuple[NotifierSlots, bool]:
        system = self._prompts.render(
            "a5-notifier",
            {
                "tenant": {"name": self._tenant.name, "locale": self._tenant.locale},
                "plan_summary_json": Spotlit(spotlight(json.dumps(summary, ensure_ascii=False), "plan_summary")),
            },
        )
        result = structured_call(
            self._provider,
            agent="notifier",
            system=system,
            user="Fill the slots for the founder's preview message.",
            schema=NOTIFIER_SCHEMA,
            check=lambda data: slot_errors(data, read_back),
            prompt_version=self._prompts.version("a5-notifier"),
        )
        return from_dict(NotifierSlots, result.data), result.repaired


def read_back_values(ops: list[dict[str, Any]], catalog: Catalog, today: date) -> list[str]:
    """Prices (before and after), every number/time in new text values, and new dates."""
    values: list[str] = []
    for op in ops:
        setting = catalog.live(op.get("key", "")) if op["op"] == "set_setting" else None
        if setting is None:
            continue
        if setting.type == "decimal":
            values += [theme.price(op["from"], setting.default), theme.price(op["to"], setting.default)]
        elif setting.type == "string":
            values += _NUMBERISH.findall(op["to"])
        elif setting.type == "date" and op["to"]:
            values.append(spoken_date(date.fromisoformat(op["to"]), today))
    return list(dict.fromkeys(values))


def spoken_date(day: date, today: date) -> str:
    """ "8 Nov", or "8 Feb 2027" when it is not this year."""
    text = f"{day.day} {day:%b}"
    return text if day.year == today.year else f"{text} {day.year}"


def slot_errors(data: dict[str, Any], read_back: list[str]) -> list[str]:
    errors = []
    slots = {name: data.get(name) or "" for name in ("headline", "where", "heads_up", "question")}
    if len(slots["headline"].split()) > MAX_HEADLINE_WORDS:
        errors.append(f"headline: at most {MAX_HEADLINE_WORDS} words")
    for name, value in slots.items():
        if _LINKISH.search(value):
            errors.append(f"{name}: no links or markup (code adds the links)")
        jargon = _JARGON.findall(value) + _REST.findall(value)
        if jargon:
            errors.append(f"{name}: avoid jargon words {sorted(set(jargon))}")
    combined = " ".join(slots.values())
    for value in read_back:
        # A whole token: no digit, "." or ":" glued on either side, so "$120" never reads back "$12".
        if not re.search(rf"(?<![\w$.:]){re.escape(value)}(?![\w]|[.:]\d)", combined, re.I):
            errors.append(f"read back {value!r} exactly as it will appear on the site")
    return errors


def fallback_slots(read_back: list[str]) -> NotifierSlots:
    """Deterministic message used if the notifier's output stays invalid after repair."""
    heads_up = "Please check these values: " + ", ".join(read_back) + "." if read_back else None
    return NotifierSlots(headline="Your website update is ready to check", where="See the preview", heads_up=heads_up)


def render_founder_message(
    slots: NotifierSlots, *, changes: list[str], preview_url: str, approve_url: str, change_url: str
) -> str:
    """`changes` is the code-rendered list of everything Approve will publish, one line per op."""
    lines = [slots.headline, f"Where: {slots.where}"]
    lines += [line for line in (slots.heads_up, slots.question) if line]
    lines += ["Approving publishes exactly these changes:", *(f"- {change}" for change in changes)]
    lines += [f"Preview: {preview_url}", f"[ Approve ] {approve_url}", f"[ Change something ] {change_url}"]
    return "\n".join(lines)

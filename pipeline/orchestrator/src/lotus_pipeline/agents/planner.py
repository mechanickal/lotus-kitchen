"""A1 Planner: choose the lowest tier and emit ops from the closed vocabulary.

The ReAct tool loop described in a1-planner.md is collapsed into
plan-and-execute here: the orchestrator runs the Context agent first and hands
the planner its evidence in one call. The planner still cannot invent targets:
`validate_plan` rejects ops outside the catalog or the request's intent,
settings and posts the Context agent did not find, and ops without evidence,
and the planner gets one repair round.
"""

from __future__ import annotations

import json

from ..catalog import Catalog
from ..compiler import validate_plan
from ..config import Tenant
from ..llm import Provider
from ..models import ChangeRequest, Plan, Targets, from_dict, structured_call, to_dict
from ..prompts import PromptLibrary, Spotlit, spotlight
from ..schema import BLOCK_ALLOWLIST, PLAN_SCHEMA

NO_FEEDBACK = "(none)"


class PlannerAgent:
    def __init__(self, provider: Provider, prompts: PromptLibrary, catalog: Catalog, tenant: Tenant):
        self._provider = provider
        self._prompts = prompts
        self._catalog = catalog
        self._tenant = tenant

    def run(self, request: ChangeRequest, targets: Targets, *, constraints: list[str]) -> tuple[Plan, bool]:
        system = self._prompts.render(
            "a1-planner",
            {
                "tenant": {"name": self._tenant.name},
                "block_allowlist": ", ".join(BLOCK_ALLOWLIST),
                "change_request_json": Spotlit(spotlight(_json(to_dict(request)), "change_request")),
                "feedback": "\n".join(f"- {item}" for item in constraints) or NO_FEEDBACK,
                "settings_catalog_compact": self._catalog.compact(),
            },
        )
        user = (
            "Evidence from the Context agent (live values were re-read from WordPress):\n"
            + spotlight(_json(evidence(targets)), "context_evidence")
            + "\nReturn the Plan JSON."
        )

        def check(data: dict) -> list[str]:
            return validate_plan(from_dict(Plan, data), self._catalog, targets, request)

        result = structured_call(
            self._provider,
            agent="planner",
            system=system,
            user=user,
            schema=PLAN_SCHEMA,
            check=check,
            prompt_version=self._prompts.version("a1-planner"),
            normalize=trim_rationale,
        )
        return from_dict(Plan, result.data), result.repaired


RATIONALE_MAX = PLAN_SCHEMA["properties"]["rationale"]["maxLength"]


def trim_rationale(data: object) -> object:
    """Cuts an over-long rationale at a word boundary instead of failing the plan.

    The rationale is audit text: it never reaches the compiler or the site. maxLength is not sent to
    the model (the API rejects it), and small local models overshoot it, sometimes even in the repair.
    """
    if isinstance(data, dict) and isinstance(data.get("rationale"), str) and len(data["rationale"]) > RATIONALE_MAX:
        cut = data["rationale"][: RATIONALE_MAX - 1].rsplit(" ", 1)[0]
        data["rationale"] = cut.rstrip(" ,;:") + "…"
    return data


def evidence(targets: Targets) -> dict:
    """What the planner may cite: ids here are the only valid evidence for ops."""
    return {
        "settings": [{"key": t.key, "live_value": t.live_value, "cite": t.cite} for t in targets.settings],
        "content": [
            {
                "post_id": t.post_id,
                "type": t.type,
                "title": t.title,
                "url": t.url,
                "excerpt": t.excerpt,
                "meta_desc": t.meta_desc,
                "base_rev": t.latest_revision,
                "cite": t.cite,
            }
            for t in targets.content
        ],
        "hardcoded_tier2": [
            {"region": t.region_id, "path": t.path, "template": t.template, "text": t.text, "cite": t.cite}
            for t in targets.hardcoded
        ],
        "ambiguous": targets.ambiguous,
    }


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)

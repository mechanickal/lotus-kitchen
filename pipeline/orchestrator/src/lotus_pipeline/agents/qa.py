"""A4 QA judge: rubric verdict on the staged preview (runs after the deterministic checks).

Production sends before/after screenshots at 1280 px and 390 px. This runtime
has no browser, so the judge reads the rendered text of every affected page,
live (before) and preview (after), with their meta descriptions and the
word-level diff that code computed, plus the brand kit for C4. The verdict's
"overall" is not trusted: code derives it from the criteria, and a verdict
that contradicts its own criteria is sent back for one repair.
"""

from __future__ import annotations

import json
from typing import Any

from ..checks import PreviewEvidence
from ..config import Tenant
from ..llm import Provider
from ..models import ChangeRequest, CheckResult, structured_call, to_dict
from ..prompts import PromptLibrary, Spotlit, spotlight
from ..schema import VERDICT_SCHEMA

MAX_PAGE_CHARS = 3000


class QAJudge:
    def __init__(self, provider: Provider, prompts: PromptLibrary, tenant: Tenant, brand_kit: str):
        self._provider = provider
        self._prompts = prompts
        self._tenant = tenant
        self._brand_kit = brand_kit

    def run(
        self,
        *,
        text: str,
        request: ChangeRequest,
        ops: list[dict[str, Any]],
        checks: list[CheckResult],
        evidence: PreviewEvidence,
    ) -> tuple[dict[str, Any], bool]:
        system = self._prompts.render(
            "a4-qa-judge",
            {
                "tenant": {"name": self._tenant.name},
                "original_text": text,
                "change_request_json": Spotlit(
                    spotlight(json.dumps(to_dict(request), ensure_ascii=False), "change_request")
                ),
                "ops_json": Spotlit(spotlight(json.dumps(ops, ensure_ascii=False), "planned_ops")),
                "deterministic_results_json": json.dumps(to_dict(checks)),
                "evidence_kind": "rendered text of each affected page, before (live) and after (preview); "
                "no screenshots in this runtime",
                "diff_regions": Spotlit(spotlight("\n".join(evidence.diff) or "(no visible text changed)", "diff")),
            },
        )
        parts = ["Screenshots are not attached in this runtime. Rendered text of each affected page:"]
        for page in evidence.pages:
            parts.append(f"{page.label} ({page.url})")
            parts.append("BEFORE (live): " + spotlight(page.before[:MAX_PAGE_CHARS], "live_render"))
            parts.append("AFTER (preview): " + spotlight(page.after[:MAX_PAGE_CHARS], "preview_render"))
            if page.meta_before is not None or page.meta_after is not None:
                parts.append(
                    "Meta description before/after: "
                    + spotlight(json.dumps([page.meta_before, page.meta_after], ensure_ascii=False), "meta")
                )
        parts += ["Brand kit (for C4):", self._brand_kit, "Return the verdict JSON."]
        result = structured_call(
            self._provider,
            agent="qa",
            system=system,
            user="\n".join(parts),
            schema=VERDICT_SCHEMA,
            check=verdict_errors,
            prompt_version=self._prompts.version("a4-qa-judge"),
        )
        return result.data, result.repaired


def criteria_pass(verdict: dict[str, Any]) -> bool:
    return all(criterion["result"] == "PASS" for criterion in verdict["criteria"].values())


def verdict_errors(verdict: dict[str, Any]) -> list[str]:
    """The rubric's own rule: overall is PASS exactly when every criterion passes."""
    expected = "PASS" if criteria_pass(verdict) else "FAIL"
    if verdict["overall"] != expected:
        return [f"overall must be {expected}: it is PASS only if every criterion passes"]
    return []

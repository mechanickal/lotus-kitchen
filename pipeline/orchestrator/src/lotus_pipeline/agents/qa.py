"""A4 QA judge: rubric verdict on the staged preview (runs after the deterministic checks).

Production sends before/after screenshots at 1280 px and 390 px to a model
from a different family than A3. This runtime has no browser, so the judge
reads the rendered preview text instead; the rubric and output are unchanged.
"""

from __future__ import annotations

import json
from typing import Any

from ..config import Tenant
from ..llm import Provider
from ..models import ChangeRequest, CheckResult, structured_call, to_dict
from ..prompts import PromptLibrary, Spotlit, spotlight
from ..schema import VERDICT_SCHEMA

DIFF_REGIONS = "not computed in this runtime (no screenshots); compare the rendered preview text"


class QAJudge:
    def __init__(self, provider: Provider, prompts: PromptLibrary, tenant: Tenant):
        self._provider = provider
        self._prompts = prompts
        self._tenant = tenant

    def run(
        self,
        *,
        text: str,
        request: ChangeRequest,
        ops: list[dict[str, Any]],
        checks: list[CheckResult],
        excerpt: str,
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
                "diff_regions": DIFF_REGIONS,
            },
        )
        user = (
            "Rendered text of the staged preview (screenshots are not attached in this runtime):\n"
            + spotlight(excerpt, "preview_render")
            + "\nReturn the verdict JSON."
        )
        result = structured_call(self._provider, agent="qa", system=system, user=user, schema=VERDICT_SCHEMA)
        return result.data, result.repaired

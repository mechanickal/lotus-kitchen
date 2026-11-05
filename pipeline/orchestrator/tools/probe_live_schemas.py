"""Time one live structured-output call per agent schema, to find schemas the API is slow to compile.

    PYTHONPATH=src python3 tools/probe_live_schemas.py        # needs ANTHROPIC_API_KEY and LOTUS_MODEL

The schemas are exactly what the pipeline sends. Each call has its own timeout and no retries, so a schema the API cannot compile shows up as a
timeout or an error on its own line instead of a silent multi-minute wait inside the pipeline.
"""

from __future__ import annotations

import os
import sys
import time

import anthropic

from lotus_pipeline import schema
from lotus_pipeline.llm import MODEL_ENV

TIMEOUT_S = float(os.environ.get("PROBE_TIMEOUT", "60"))
SCHEMAS = {
    "intake": schema.INTAKE_API_SCHEMA,
    "context": schema.api_shape(schema.CONTEXT_SCHEMA),
    "planner": schema.api_shape(schema.PLAN_SCHEMA),
    "qa": schema.api_shape(schema.VERDICT_SCHEMA),
    "notifier": schema.api_shape(schema.NOTIFIER_SCHEMA),
}


def main() -> int:
    model = os.environ.get(MODEL_ENV)
    if not model:
        print(f"set {MODEL_ENV} first", file=sys.stderr)
        return 2
    client = anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=0)
    failures = 0
    for agent, agent_schema in SCHEMAS.items():
        started = time.monotonic()
        try:
            response = client.messages.create(
                model=model,
                max_tokens=4000,
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema.for_api(agent_schema)},
                },
                messages=[{"role": "user", "content": "Return a short, valid example object for this schema."}],
            )
            outcome = f"ok ({response.stop_reason})"
        except anthropic.APITimeoutError:
            outcome, failures = f"TIMEOUT after {TIMEOUT_S:.0f}s", failures + 1
        except anthropic.APIError as exc:
            outcome, failures = f"ERROR {getattr(exc, 'status_code', '')} {getattr(exc, 'message', exc)}", failures + 1
        print(f"{agent:<9} {time.monotonic() - started:6.1f}s  {outcome}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

"""Time one live structured-output call per agent schema, to find schemas a model is slow to handle.

    PYTHONPATH=src python3 tools/probe_live_schemas.py
    LOTUS_PROVIDER=ollama LOTUS_MODEL=qwen3:4b PYTHONPATH=src python3 tools/probe_live_schemas.py

Uses the same provider and schema shapes as the pipeline (anthropic by default: needs
ANTHROPIC_API_KEY; ollama: needs a running Ollama). One line per agent with seconds and the
outcome, so a schema the model cannot handle shows up on its own line.
"""

from __future__ import annotations

import json
import os
import sys
import time

from lotus_pipeline import schema
from lotus_pipeline.llm import AgentCall, AnthropicProvider, OllamaProvider, ProviderError

SCHEMAS = {
    "intake": schema.INTAKE_API_SCHEMA,
    "context": schema.api_shape(schema.CONTEXT_SCHEMA),
    "planner": schema.api_shape(schema.PLAN_SCHEMA),
    "qa": schema.api_shape(schema.VERDICT_SCHEMA),
    "notifier": schema.api_shape(schema.NOTIFIER_SCHEMA),
}


def main() -> int:
    os.environ.setdefault("LOTUS_PROGRESS", "0")
    name = os.environ.get("LOTUS_PROVIDER", "anthropic")
    timeout = float(os.environ.get("PROBE_TIMEOUT", "120"))
    try:
        if name == "ollama":
            provider = OllamaProvider(timeout=timeout)
        else:
            import anthropic

            provider = AnthropicProvider(client=anthropic.Anthropic(timeout=timeout, max_retries=0))
    except ProviderError as exc:
        print(exc, file=sys.stderr)
        return 2
    failures = 0
    for agent, agent_schema in SCHEMAS.items():
        call = AgentCall(
            agent=agent,
            system="You produce JSON that matches the given schema.",
            messages=[{"role": "user", "content": "Return a short, valid example object for this schema."}],
            schema=agent_schema,
            api_schema=agent_schema,
            max_tokens=4000,
        )
        started = time.monotonic()
        try:
            json.loads(provider.complete(call).text)
            outcome = "ok"
        except ProviderError as exc:
            outcome, failures = f"ERROR {exc}", failures + 1
        except ValueError:
            outcome, failures = "ERROR answer is not valid JSON", failures + 1
        except Exception as exc:  # anthropic timeouts and connection errors
            outcome, failures = f"ERROR {type(exc).__name__}: {exc}", failures + 1
        print(f"{agent:<9} {time.monotonic() - started:6.1f}s  {outcome}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

"""Model providers: the live Anthropic API, and a fixture replayer for offline runs.

Providers only turn a prompt into raw JSON text (plus token usage). Parsing,
schema validation and the single repair attempt live in models.structured_call,
so every provider is held to the same output contract. MeteredProvider records
each call's agent, prompt version, model and tokens for the audit trail.

The reference runs every agent on the one model named by $LOTUS_MODEL; the
per-agent model tiers of README section 3 are approximated with per-agent
effort (DEFAULT_EFFORT).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from . import paths
from .schema import for_api

MODEL_ENV = "LOTUS_MODEL"
EFFORT_ENV = "LOTUS_EFFORT"
DEFAULT_MAX_TOKENS = 16000

# Effort per agent: extraction and slot filling are easy, planning is not.
DEFAULT_EFFORT = {"intake": "low", "context": "low", "planner": "high", "qa": "medium", "notifier": "low"}


@dataclass
class AgentCall:
    agent: str
    system: str
    messages: list[dict[str, str]]
    schema: dict[str, Any]
    prompt_version: str = ""  # PromptLibrary.version() of the agent's template
    max_tokens: int = DEFAULT_MAX_TOKENS
    api_schema: dict[str, Any] | None = None  # sent to the API instead of `schema` when the API needs a simpler shape


@dataclass
class Completion:
    text: str
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)


class Provider(Protocol):
    def complete(self, call: AgentCall) -> Completion:
        """Return the model's raw text answer for `call`."""


class ProviderError(RuntimeError):
    """The provider could not produce an answer (network, quota, configuration)."""


class ProviderRefusal(ProviderError):
    """The model declined the request (stop_reason == "refusal")."""


class ProviderTruncated(ProviderError):
    """The answer hit max_tokens and is incomplete."""


class FixtureMissing(ProviderError):
    """No recorded output exists for this (case, agent, sample index)."""


class AnthropicProvider:
    """Claude via the official SDK, with JSON-schema structured outputs.

    The model id is read from $LOTUS_MODEL and never hard-coded. Sampling
    temperature is not sent (current models reject it); self-consistency comes
    from independent requests. The SDK retries 408/409/429/5xx itself.
    """

    def __init__(
        self,
        model: str | None = None,
        *,
        client: Any = None,
        timeout: float = 120.0,
        max_retries: int = 3,
        effort: dict[str, str] | None = None,
    ) -> None:
        self.model = model or os.environ.get(MODEL_ENV, "")
        if not self.model:
            raise ProviderError(f"set {MODEL_ENV} to the model id the live provider should use")
        if client is None:
            try:
                import anthropic
            except ImportError as exc:  # optional dependency
                raise ProviderError("install the llm extra: pip install 'lotus-pipeline[llm]'") from exc
            client = anthropic.Anthropic(timeout=timeout, max_retries=max_retries)
        self._client = client
        self._effort = _effort_table(effort)

    def complete(self, call: AgentCall) -> Completion:
        import anthropic

        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": for_api(call.api_schema or call.schema)}
        }
        if self._effort.get(call.agent):
            output_config["effort"] = self._effort[call.agent]
        # Live calls take seconds each and one founder request makes several, so report progress on
        # stderr (stdout stays clean for callers that capture it). LOTUS_PROGRESS=0 silences it.
        progress = os.environ.get("LOTUS_PROGRESS", "1") != "0"
        started = time.monotonic()
        if progress:
            print(
                f"  ... {call.agent} (effort {self._effort.get(call.agent, 'default')})",
                end="",
                file=sys.stderr,
                flush=True,
            )
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=call.max_tokens,
                # Intake sends the same system prompt for all three samples (and the repair round),
                # so it is cached; prompts below the model's minimum cacheable length are not.
                system=[{"type": "text", "text": call.system, "cache_control": {"type": "ephemeral"}}],
                messages=call.messages,
                output_config=output_config,
            )
        except anthropic.RateLimitError as exc:
            raise ProviderError(f"{call.agent}: rate limited after SDK retries") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"{call.agent}: API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(f"{call.agent}: cannot reach the API") from exc
        finally:
            if progress:
                print(f" {time.monotonic() - started:.1f}s", file=sys.stderr, flush=True)

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise ProviderRefusal(f"{call.agent}: model declined ({getattr(details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise ProviderTruncated(f"{call.agent}: output truncated at max_tokens={call.max_tokens}")
        text = "".join(block.text for block in response.content if block.type == "text")
        return Completion(text=text, model=getattr(response, "model", self.model), usage=_usage(response))


class FixtureProvider:
    """Replays recorded agent outputs for one golden case.

    Fixture files (evals/fixtures/<case>.json) map agent name -> list of outputs.
    The n-th call to an agent within a run gets the n-th output, so intake
    samples, repair attempts and rework rounds replay in the order they happen.
    A string entry is returned verbatim, which is how malformed output is recorded.
    """

    def __init__(self, case_id: str, *, fixtures: dict[str, Any] | None = None, directory: Path | None = None):
        self.case_id = case_id
        self.fixture = fixtures if fixtures is not None else load_fixture(case_id, directory)
        self.calls: list[AgentCall] = []
        self._next_index: dict[str, int] = defaultdict(int)

    def complete(self, call: AgentCall) -> Completion:
        self.calls.append(call)
        index = self._next_index[call.agent]
        self._next_index[call.agent] += 1
        outputs = self.fixture.get(call.agent, [])
        if index >= len(outputs):
            raise FixtureMissing(f"{self.case_id}: no fixture for agent {call.agent!r} sample {index}")
        output = outputs[index]
        return Completion(output if isinstance(output, str) else json.dumps(output, ensure_ascii=False), "fixture")


@dataclass
class CallRecord:
    agent: str
    prompt_version: str
    model: str  # a hash of the model id, so audit exports never carry the id itself
    usage: dict[str, int]


class MeteredProvider:
    """Wraps a provider and keeps one CallRecord per call until the pipeline drains them into the audit."""

    def __init__(self, inner: Provider):
        self.inner = inner
        self._records: list[CallRecord] = []

    def complete(self, call: AgentCall) -> Completion:
        completion = self.inner.complete(call)
        model = hashlib.sha256(completion.model.encode()).hexdigest()[:12] if completion.model else ""
        self._records.append(CallRecord(call.agent, call.prompt_version, model, dict(completion.usage)))
        return completion

    def drain(self) -> list[CallRecord]:
        records, self._records = self._records, []
        return records


def load_fixture(case_id: str, directory: Path | None = None) -> dict[str, Any]:
    path = (directory or paths.fixtures_dir()) / f"{case_id}.json"
    if not path.is_file():
        raise FixtureMissing(f"no fixture file {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _usage(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    names = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {name: value for name in names if isinstance(value := getattr(usage, name, None), int)}


def _effort_table(overrides: dict[str, str] | None) -> dict[str, str]:
    """Per-agent effort; $LOTUS_EFFORT forces one level, or "none" to omit the parameter."""
    forced = os.environ.get(EFFORT_ENV, "").strip().lower()
    if forced == "none":
        return {}
    table = {agent: forced for agent in DEFAULT_EFFORT} if forced else dict(DEFAULT_EFFORT)
    table.update(overrides or {})
    return table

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
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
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
        effort = self._effort.get(call.agent, "default")
        with _progress(call.agent, f"effort {effort}"):
            response = self._create(anthropic, call, output_config)
        return self._finish(call, response)

    def _create(self, anthropic: Any, call: AgentCall, output_config: dict[str, Any]) -> Any:
        try:
            return self._client.messages.create(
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

    def _finish(self, call: AgentCall, response: Any) -> Completion:
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise ProviderRefusal(f"{call.agent}: model declined ({getattr(details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise ProviderTruncated(f"{call.agent}: output truncated at max_tokens={call.max_tokens}")
        text = "".join(block.text for block in response.content if block.type == "text")
        return Completion(text=text, model=getattr(response, "model", self.model), usage=_usage(response))


OLLAMA_HOST_ENV = "OLLAMA_HOST"
OLLAMA_DEFAULT_HOST = "http://127.0.0.1:11434"
OLLAMA_NUM_CTX = 8192  # Ollama's default context is small enough to silently cut our prompts


class OllamaProvider:
    """A local model served by Ollama (e.g. qwen3:4b, gemma3:4b, phi4-mini), stdlib HTTP only.

    Calls /api/chat with the same JSON schema the live API gets (Ollama constrains the output to
    it), so parsing, validation and repair are unchanged. The model comes from $LOTUS_MODEL and the
    server from $OLLAMA_HOST. $LOTUS_THINK=false turns off thinking for models that think by
    default (Qwen3), which is much faster; models without a thinking mode need nothing.
    """

    def __init__(
        self,
        model: str | None = None,
        *,
        host: str | None = None,
        timeout: float | None = None,
        num_ctx: int | None = None,
        think: bool | None = None,
    ) -> None:
        self.model = model or os.environ.get(MODEL_ENV, "")
        if not self.model:
            raise ProviderError(f"set {MODEL_ENV} to an Ollama model tag, e.g. qwen3:4b")
        self.host = _ollama_url(host or os.environ.get(OLLAMA_HOST_ENV) or OLLAMA_DEFAULT_HOST)
        # The first call also loads the model into memory, so allow more than one answer's time.
        self.timeout = timeout or float(os.environ.get("LOTUS_TIMEOUT", "180"))
        self.num_ctx = num_ctx or int(os.environ.get("LOTUS_NUM_CTX", str(OLLAMA_NUM_CTX)))
        if think is None:
            flag = os.environ.get("LOTUS_THINK", "").strip().lower()
            think = {"true": True, "false": False}.get(flag)
        self.think = think

    def complete(self, call: AgentCall) -> Completion:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": call.system}, *call.messages],
            "format": for_api(call.api_schema or call.schema),
            "stream": False,
            "options": {"num_ctx": self.num_ctx, "num_predict": call.max_tokens},
        }
        if self.think is not None:
            body["think"] = self.think
        request = urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _progress(call.agent, f"local {self.model}"):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = _ollama_error(exc)
                if exc.code == 404:
                    raise ProviderError(
                        f"{call.agent}: model {self.model!r} not found: run `ollama pull {self.model}`"
                    ) from exc
                raise ProviderError(f"{call.agent}: Ollama error {exc.code}: {detail}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                raise ProviderError(
                    f"{call.agent}: cannot reach Ollama at {self.host} ({reason}); is it running (`ollama serve`)?"
                ) from exc
        if data.get("done_reason") == "length":
            raise ProviderTruncated(f"{call.agent}: output truncated at num_predict={call.max_tokens}")
        text = (data.get("message") or {}).get("content", "")
        usage = {
            name: value
            for name, key in (("input_tokens", "prompt_eval_count"), ("output_tokens", "eval_count"))
            if isinstance(value := data.get(key), int)
        }
        return Completion(text=text, model=data.get("model", self.model), usage=usage)


def _ollama_url(host: str) -> str:
    host = host.strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    # OLLAMA_HOST=0.0.0.0 tells the server to listen everywhere; a client must use loopback.
    return host.replace("://0.0.0.0", "://127.0.0.1")


def _ollama_error(exc: urllib.error.HTTPError) -> str:
    try:
        return json.loads(exc.read().decode("utf-8")).get("error", exc.reason)
    except (ValueError, AttributeError):
        return str(exc.reason)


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


_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")


def roll_dates_forward(fixture: dict[str, Any], today: date) -> tuple[dict[str, Any], int]:
    """Moves a fixture's dates forward by whole weeks if any of them is already before `today`.

    Fixtures are recorded against the golden case's fixed "now" (the evals pin that clock). Replayed against a
    real site, which renders with the real calendar, "closed this Sunday" can already be over, and the preview
    checks rightly refuse a notice that would never show. Every date moves by the same number of weeks, so
    weekdays and the gaps between dates stay as recorded; "2026-11-08" and its "8 Nov" wording both move.
    Returns the (possibly new) fixture and the number of days moved (0 when nothing was in the past).
    """
    text = json.dumps(fixture, ensure_ascii=False)
    dates = set()
    for match in _ISO_DATE.finditer(text):
        try:
            dates.add(date(*map(int, match.groups())))
        except ValueError:
            continue
    past = [d for d in dates if d < today]
    if not past:
        return fixture, 0
    shift = timedelta(weeks=-(-(today - min(past)).days // 7))
    # One pass per pattern, so a date moved onto another recorded date is not moved twice.
    iso = {d.isoformat(): (d + shift).isoformat() for d in dates}
    text = _ISO_DATE.sub(lambda m: iso.get(m.group(0), m.group(0)), text)
    wording = {_day_month(d): _day_month(d + shift) for d in dates}
    pattern = "|".join(re.escape(w) for w in sorted(wording, key=len, reverse=True))
    text = re.sub(rf"(?<!\d)({pattern})(?![a-z])", lambda m: wording[m.group(1)], text)
    return json.loads(text), shift.days


def _day_month(d: date) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]}"


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@contextmanager
def _progress(agent: str, detail: str) -> Iterator[None]:
    """One stderr line per live call (stdout stays clean for callers that capture it).

    Live calls take seconds each and one founder request makes several. LOTUS_PROGRESS=0 silences it.
    """
    show = os.environ.get("LOTUS_PROGRESS", "1") != "0"
    started = time.monotonic()
    if show:
        print(f"  ... {agent} ({detail})", end="", file=sys.stderr, flush=True)
    try:
        yield
    finally:
        if show:
            print(f" {time.monotonic() - started:.1f}s", file=sys.stderr, flush=True)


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

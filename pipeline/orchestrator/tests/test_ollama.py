"""OllamaProvider against a fake Ollama server speaking the /api/chat protocol."""

from __future__ import annotations

import json
import threading
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from lotus_pipeline.llm import AgentCall, FixtureProvider, OllamaProvider, ProviderError, ProviderTruncated
from lotus_pipeline.pipeline import Pipeline
from lotus_pipeline.schema import api_shape, for_api
from lotus_pipeline.state import State, Store

from .conftest import SECRETS, TENANT

# Which agent a request is for, read from the JSON schema it sends as `format`.
_AGENT_BY_FIELD = {
    "requests": "intake",
    "queries": "context",
    "ops": "planner",
    "criteria": "qa",
    "headline": "notifier",
}


class FakeOllama:
    """Records every request; answers with `reply(body)` or a fixed status/error."""

    def __init__(self, reply: Any = None, status: int = 200, error: str = "") -> None:
        self.reply, self.status, self.error = reply, status, error
        self.requests: list[dict[str, Any]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (http.server API)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                if fake.status != 200:
                    payload = {"error": fake.error}
                else:
                    payload = fake.reply(body)
                raw = json.dumps(payload).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_ollama() -> Iterator[Any]:
    servers: list[FakeOllama] = []

    def start(**kwargs: Any) -> FakeOllama:
        servers.append(FakeOllama(**kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


def _chat(content: str, **extra: Any) -> dict[str, Any]:
    return {"model": "qwen3:4b", "message": {"role": "assistant", "content": content}, "done": True, **extra}


def _call(schema: dict[str, Any]) -> AgentCall:
    return AgentCall(
        agent="notifier", system="sys", messages=[{"role": "user", "content": "hi"}], schema=schema, max_tokens=500
    )


def test_request_carries_the_api_schema_context_size_and_think_flag(fake_ollama) -> None:
    server = fake_ollama(reply=lambda body: _chat('{"ok": true}', prompt_eval_count=12, eval_count=3))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    provider = OllamaProvider("qwen3:4b", host=server.url, think=False, num_ctx=8192)
    completion = provider.complete(_call(schema))

    body = server.requests[0]
    assert body["model"] == "qwen3:4b" and body["stream"] is False and body["think"] is False
    assert body["format"] == for_api(schema)
    assert body["options"] == {"num_ctx": 8192, "num_predict": 500}
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert completion.text == '{"ok": true}'
    assert completion.usage == {"input_tokens": 12, "output_tokens": 3}


def test_think_is_omitted_unless_configured(fake_ollama, monkeypatch) -> None:
    monkeypatch.delenv("LOTUS_THINK", raising=False)
    server = fake_ollama(reply=lambda body: _chat("{}"))
    OllamaProvider("gemma3:4b", host=server.url).complete(_call({"type": "object"}))
    assert "think" not in server.requests[0]


def test_missing_model_says_how_to_pull_it(fake_ollama) -> None:
    server = fake_ollama(status=404, error='model "phi4-mini" not found, try pulling it first')
    with pytest.raises(ProviderError, match=r"ollama pull phi4-mini"):
        OllamaProvider("phi4-mini", host=server.url).complete(_call({"type": "object"}))


def test_unreachable_server_is_a_clear_provider_error() -> None:
    with pytest.raises(ProviderError, match=r"cannot reach Ollama.*ollama serve"):
        OllamaProvider("qwen3:4b", host="http://127.0.0.1:9", timeout=2).complete(_call({"type": "object"}))


def test_truncated_answer_is_reported(fake_ollama) -> None:
    server = fake_ollama(reply=lambda body: _chat('{"ok":', done_reason="length"))
    with pytest.raises(ProviderTruncated):
        OllamaProvider("qwen3:4b", host=server.url).complete(_call({"type": "object"}))


@pytest.mark.parametrize(
    ("raw", "url"),
    [
        ("0.0.0.0:11434", "http://127.0.0.1:11434"),
        ("localhost:11434/", "http://localhost:11434"),
        ("https://gpu-box:11434", "https://gpu-box:11434"),
    ],
)
def test_host_forms(raw: str, url: str) -> None:
    assert OllamaProvider("m", host=raw).host == url


def test_whole_pipeline_runs_on_ollama_in_fast_mode(fake_ollama, catalog, clock, wp) -> None:
    """g01 through the real agents and checks, with every model answer served over /api/chat."""
    replay = FixtureProvider("g01")

    def reply(body: dict[str, Any]) -> dict[str, Any]:
        fields = body["format"]["properties"]
        agent = next(name for field, name in _AGENT_BY_FIELD.items() if field in fields)
        answer = replay.complete(AgentCall(agent=agent, system="", messages=[], schema={})).text
        return _chat(answer)

    server = fake_ollama(reply=reply)
    pipeline = Pipeline(
        provider=OllamaProvider("qwen3:4b", host=server.url, think=False),
        wp=wp,
        store=Store(),
        catalog=catalog,
        tenant=TENANT,
        secrets_=SECRETS,
        clock=clock,
        sleep=lambda _seconds: None,
        fast=True,
    )
    record = pipeline.submit("change the lunch promo price to $12", case_id="g01")[0]

    assert record.state is State.FOUNDER_PREVIEW
    assert record.changeset.ops[0]["key"] == "promo_lunch" and record.changeset.ops[0]["to"] == "12.00"
    calls = Counter(
        next(n for f, n in _AGENT_BY_FIELD.items() if f in r["format"]["properties"]) for r in server.requests
    )
    # Fast mode: one intake sample and no LLM judge for a Tier 0 change.
    assert calls == {"intake": 1, "context": 1, "planner": 1, "notifier": 1}
    assert all(r["format"] == for_api(r["format"]) for r in server.requests)
    assert record.verdict.overall == "PASS"
    planner_format = next(r["format"] for r in server.requests if "ops" in r["format"]["properties"])
    assert planner_format == for_api(api_shape(_plan_schema()))


def _plan_schema() -> dict[str, Any]:
    from lotus_pipeline.schema import PLAN_SCHEMA

    return PLAN_SCHEMA

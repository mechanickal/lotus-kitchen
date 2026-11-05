"""Provider layer without network: the Anthropic provider is exercised with a stub client."""

from types import SimpleNamespace

import pytest

from lotus_pipeline.llm import (
    AgentCall,
    AnthropicProvider,
    FixtureMissing,
    FixtureProvider,
    MeteredProvider,
    ProviderError,
    ProviderRefusal,
)
from lotus_pipeline.schema import INTAKE_SCHEMA

pytest.importorskip("anthropic")


class StubMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def _response(stop_reason="end_turn", text='{"ok": true}'):
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=None,
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=1200, output_tokens=80, cache_read_input_tokens=1000),
    )


def _call(agent="intake"):
    return AgentCall(agent=agent, system="sys", messages=[{"role": "user", "content": "hi"}], schema=INTAKE_SCHEMA)


def test_model_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("LOTUS_MODEL", raising=False)
    with pytest.raises(ProviderError, match="LOTUS_MODEL"):
        AnthropicProvider(client=object())
    monkeypatch.setenv("LOTUS_MODEL", "model-under-test")
    assert AnthropicProvider(client=object()).model == "model-under-test"


def test_request_uses_structured_output_and_per_agent_effort(monkeypatch):
    monkeypatch.setenv("LOTUS_MODEL", "model-under-test")
    monkeypatch.delenv("LOTUS_EFFORT", raising=False)
    stub = StubMessages(_response())
    provider = AnthropicProvider(client=SimpleNamespace(messages=stub))
    completion = provider.complete(_call("planner"))
    assert completion.text == '{"ok": true}'
    assert completion.usage == {"input_tokens": 1200, "output_tokens": 80, "cache_read_input_tokens": 1000}

    sent = stub.kwargs
    assert sent["model"] == "model-under-test" and "temperature" not in sent
    assert sent["system"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert sent["output_config"]["effort"] == "high"
    schema = sent["output_config"]["format"]["schema"]
    assert sent["output_config"]["format"]["type"] == "json_schema" and schema["additionalProperties"] is False
    assert "maxItems" not in str(schema) and "maxItems" in str(INTAKE_SCHEMA)  # unsupported keywords stripped


def test_effort_can_be_disabled(monkeypatch):
    monkeypatch.setenv("LOTUS_MODEL", "model-under-test")
    monkeypatch.setenv("LOTUS_EFFORT", "none")
    stub = StubMessages(_response())
    AnthropicProvider(client=SimpleNamespace(messages=stub)).complete(_call())
    assert "effort" not in stub.kwargs["output_config"]


@pytest.mark.parametrize("stop_reason, error", [("refusal", ProviderRefusal), ("max_tokens", ProviderError)])
def test_refusals_and_truncation_are_typed(monkeypatch, stop_reason, error):
    monkeypatch.setenv("LOTUS_MODEL", "model-under-test")
    provider = AnthropicProvider(client=SimpleNamespace(messages=StubMessages(_response(stop_reason))))
    with pytest.raises(error):
        provider.complete(_call())


def test_fixture_provider_replays_in_call_order():
    provider = FixtureProvider("t1", fixtures={"intake": [{"n": 1}, "raw text"]})
    assert provider.complete(_call()).text == '{"n": 1}'
    assert provider.complete(_call()).text == "raw text"
    with pytest.raises(FixtureMissing, match="sample 2"):
        provider.complete(_call())


def test_metered_provider_records_prompt_version_and_tokens_without_the_model_id(monkeypatch):
    monkeypatch.setenv("LOTUS_MODEL", "model-under-test")
    metered = MeteredProvider(AnthropicProvider(client=SimpleNamespace(messages=StubMessages(_response()))))
    call = _call("planner")
    call.prompt_version = "abc123"
    metered.complete(call)
    [record] = metered.drain()
    assert (record.agent, record.prompt_version, record.usage["output_tokens"]) == ("planner", "abc123", 80)
    assert record.model and "model-under-test" not in record.model
    assert metered.drain() == []

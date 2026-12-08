"""The structured-output seam and the price table (infra/llm, decisions D1/D3)."""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest

from solverah.infra import llm
from solverah.infra.llm import FakeStructuredLLM, StructuredResult, Usage, estimate_cost_usd


def test_without_a_key_the_seam_raises_the_typed_failure(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(llm.LLMProviderUnavailable):
        llm.get_structured_llm()


def test_the_fake_returns_scripted_answers_with_usage_and_records_calls():
    usage = Usage(input_tokens=10, cached_input_tokens=4, output_tokens=3, reasoning_tokens=1)
    fake = FakeStructuredLLM(script=[{"a": 1}, ValueError("boom")], usage=usage)
    result = fake.complete_json([{"role": "user", "content": "hi"}], {}, "m", 2.0, "low")
    assert result == StructuredResult(data={"a": 1}, usage=usage, model="m")
    with pytest.raises(ValueError):
        fake.complete_json([], {}, "m", 2.0)
    assert [c.reasoning_effort for c in fake.calls] == ["low", None]
    with pytest.raises(AssertionError, match="exhausted"):
        fake.complete_json([], {}, "m", 2.0)


def test_the_fake_accepts_a_callable_script():
    fake = FakeStructuredLLM(script=lambda call: {"echo": call.messages[-1]["content"]})
    assert fake.complete_json([{"role": "user", "content": "x"}], {}, "m", 1.0).data == {"echo": "x"}


def test_model_defaults_are_the_d1_choices(monkeypatch):
    monkeypatch.delenv("SOLVERAH_REFLECTION_MODEL", raising=False)
    monkeypatch.delenv("SOLVERAH_REFLECTION_SAFETY_MODEL", raising=False)
    assert llm.reflection_model() == "gpt-6.2-sol"
    assert llm.reflection_safety_model() == "gpt-6-luna"
    assert llm.REFLECTION_REASONING_EFFORT == "low"
    assert llm.REFLECTION_SAFETY_REASONING_EFFORT == "none"


def test_model_ids_have_env_overrides(monkeypatch):
    monkeypatch.setenv("SOLVERAH_REFLECTION_MODEL", " gpt-6.1-terra ")
    monkeypatch.setenv("SOLVERAH_REFLECTION_SAFETY_MODEL", "gpt-6.2-astra")
    assert llm.reflection_model() == "gpt-6.1-terra"
    assert llm.reflection_safety_model() == "gpt-6.2-astra"


def test_cost_of_a_plain_call():
    # 1,000 in @ $2.00/M + 200 out @ $10.00/M = 0.002 + 0.002
    assert estimate_cost_usd("gpt-6.2-sol", Usage(input_tokens=1000, output_tokens=200)) == Decimal("0.004000")


def test_cached_tokens_are_billed_at_the_cached_rate_not_twice():
    # 1,000 in of which 800 cached: 200 @ $2.00/M + 800 @ $0.10/M = 0.0004 + 0.00008
    usage = Usage(input_tokens=1000, cached_input_tokens=800, output_tokens=0)
    assert estimate_cost_usd("gpt-6.2-sol", usage) == Decimal("0.000480")


def test_reasoning_tokens_are_billed_as_output():
    # output_tokens includes the reasoning subset; both priced at the output rate.
    with_reasoning = Usage(input_tokens=0, output_tokens=1000, reasoning_tokens=900)
    without = Usage(input_tokens=0, output_tokens=1000)
    assert estimate_cost_usd("gpt-6-luna", with_reasoning) == Decimal("0.000500")
    assert estimate_cost_usd("gpt-6-luna", with_reasoning) == estimate_cost_usd("gpt-6-luna", without)


@pytest.mark.parametrize(
    "model, expected",
    [("gpt-6.2-astra", Decimal("0.048000")), ("gpt-6.1-terra", Decimal("0.006000"))],
)
def test_every_priced_model_uses_its_row(model, expected):
    assert estimate_cost_usd(model, Usage(input_tokens=1000, output_tokens=1000)) == expected


def test_an_unknown_model_costs_none_and_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="solverah.llm.pricing"):
        assert estimate_cost_usd("gpt-unknown", Usage(input_tokens=5)) is None
    assert "gpt-unknown" in caplog.text

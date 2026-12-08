"""The structured-output adapter (wave 2): request shaping, usage, failures, the seam.

The SDK client is a stub injected into the adapter -- no test builds a real
client that sends, reads a real key, or reaches a network.
"""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from solverah.domain.reflection import library
from solverah.domain.reflection.output import main_output_schema, parse_main_output
from solverah.infra import llm
from solverah.infra.llm import openai_structured, spend_ledger
from solverah.infra.llm.openai_structured import (
    STRUCTURED_MAX_OUTPUT_TOKENS,
    OpenAIStructuredLLM,
    StructuredOutputError,
    build_request,
    strict_schema_problems,
)
from solverah.infra.llm.pricing import estimate_cost_usd
from solverah.infra.llm.structured import Usage

from reflection_support import main_output

#: The main output schema for the SHIPPED question intents.
MAIN_OUTPUT_SCHEMA = main_output_schema(library.cached_config().question_intents)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["a"],
    "properties": {"a": {"type": "string"}},
}
MESSAGES = [
    {"role": "system", "content": "rules"},
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "hello"},
    {"role": "system", "content": "re-run"},
]


@pytest.fixture(autouse=True)
def _no_key_no_ledger(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv(spend_ledger.LEDGER_PATH_VAR, raising=False)
    monkeypatch.delenv(spend_ledger.CAP_VAR, raising=False)


def _response(data=None, *, text=None, status="completed", model="gpt-6.2-sol-2026-11-30", usage=True, output=()):
    return SimpleNamespace(
        status=status,
        incomplete_details=SimpleNamespace(reason="max_output_tokens") if status == "incomplete" else None,
        output=list(output),
        output_text=text if text is not None else json.dumps(data if data is not None else {"a": "x"}),
        model=model,
        usage=SimpleNamespace(
            input_tokens=1200,
            input_tokens_details=SimpleNamespace(cached_tokens=1024, cache_write_tokens=0),
            output_tokens=300,
            output_tokens_details=SimpleNamespace(reasoning_tokens=120),
            total_tokens=1500,
        )
        if usage
        else None,
    )


class StubSDK:
    """Records ``responses.create`` kwargs and answers from a script."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []
        self.responses = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


# ── request shaping ────────────────────────────────────────────────────────


def test_the_request_is_strict_json_schema_unstored_with_effort_and_ceiling():
    sdk = StubSDK(_response())
    OpenAIStructuredLLM(api_key="k", client=sdk).complete_json(MESSAGES, SCHEMA, "gpt-6.2-sol", 7.5, "low")
    (request,) = sdk.requests
    assert request["model"] == "gpt-6.2-sol"
    assert request["input"] == MESSAGES
    fmt = request["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["schema"] == SCHEMA
    assert fmt["name"].startswith("structured_") and len(fmt["name"]) <= 64
    assert request["reasoning"] == {"effort": "low"}
    assert request["max_output_tokens"] == STRUCTURED_MAX_OUTPUT_TOKENS
    assert request["store"] is False
    assert request["prompt_cache_key"] == fmt["name"]
    assert request["timeout"] == 7.5  # the caller's per-call budget, passed through


def test_effort_none_is_sent_and_no_effort_omits_the_field():
    assert build_request(MESSAGES, SCHEMA, "gpt-6-luna", "none")["reasoning"] == {"effort": "none"}
    assert "reasoning" not in build_request(MESSAGES, SCHEMA, "gpt-6-luna", None)


def test_the_schema_name_is_stable_per_schema_and_differs_between_schemas():
    one = build_request(MESSAGES, SCHEMA, "m", None)["text"]["format"]["name"]
    again = build_request(MESSAGES, dict(SCHEMA), "m", None)["text"]["format"]["name"]
    other = build_request(MESSAGES, MAIN_OUTPUT_SCHEMA, "m", None)["text"]["format"]["name"]
    assert one == again != other


def test_a_marked_message_carries_an_explicit_cache_breakpoint_and_others_stay_plain():
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "system", "content": "reference", "cache_breakpoint": True},
        {"role": "user", "content": "hi"},
    ]
    request = build_request(messages, SCHEMA, "gpt-6.2-sol", "low")
    assert request["input"] == [
        {"role": "system", "content": "rules"},
        {
            "role": "system",
            "content": [
                {"type": "input_text", "text": "reference", "prompt_cache_breakpoint": {"mode": "explicit"}}
            ],
        },
        {"role": "user", "content": "hi"},
    ]
    # Implicit mode stays on (the default): no prompt_cache_options sent.
    assert "prompt_cache_options" not in request


def test_an_assistant_message_cannot_carry_a_breakpoint():
    with pytest.raises(ValueError, match="assistant"):
        build_request([{"role": "assistant", "content": "x", "cache_breakpoint": True}], SCHEMA, "m", None)


def test_the_main_call_messages_mark_three_breakpoints_in_the_request():
    from solverah.domain.reflection import prompting
    from solverah.domain.reflection.state import new_state

    config = library.cached_config()
    messages = prompting.build_main_messages(
        state=new_state("s", "ge4"), history=[], user_text="hello", entry_label="label",
        question_intents=list(config.question_intents.values()),
    )
    request = build_request(messages, MAIN_OUTPUT_SCHEMA, "gpt-6.2-sol", "low")
    marked = [i for i, item in enumerate(request["input"]) if isinstance(item["content"], list)]
    assert marked == [1, 2, 3]


def test_the_ledger_estimate_reads_the_text_of_a_marked_message(tmp_path):
    ledger = spend_ledger.SpendLedger(tmp_path / "l.jsonl", Decimal("40"))
    adapter = OpenAIStructuredLLM(api_key="k", client=StubSDK(_response()), ledger=ledger)
    adapter.complete_json([{"role": "system", "content": "x" * 4000, "cache_breakpoint": True}], SCHEMA, "gpt-6.2-sol", 5.0)
    reserve = json.loads((tmp_path / "l.jsonl").read_text(encoding="utf-8").splitlines()[0])
    plain = spend_ledger.worst_case_cost_usd(
        "gpt-6.2-sol", spend_ledger.estimate_input_tokens(["x" * 4000, json.dumps(build_request(
            [{"role": "user", "content": "y"}], SCHEMA, "m", None)["text"])]), STRUCTURED_MAX_OUTPUT_TOKENS)
    assert Decimal(reserve["estimate_usd"]) == plain


def test_an_unknown_role_is_refused_before_sending():
    sdk = StubSDK()
    with pytest.raises(ValueError, match="role"):
        OpenAIStructuredLLM(api_key="k", client=sdk).complete_json(
            [{"role": "tool", "content": "x"}], SCHEMA, "m", 1.0
        )
    assert sdk.requests == []


# ── usage and the answer ───────────────────────────────────────────────────


def test_usage_maps_cached_and_reasoning_subsets_and_the_served_model_is_reported():
    sdk = StubSDK(_response({"a": "y"}))
    result = OpenAIStructuredLLM(api_key="k", client=sdk).complete_json(MESSAGES, SCHEMA, "gpt-6.2-sol", 5.0)
    assert result.data == {"a": "y"}
    assert result.usage == Usage(input_tokens=1200, cached_input_tokens=1024, output_tokens=300, reasoning_tokens=120)
    assert result.model == "gpt-6.2-sol-2026-11-30"


def test_cache_write_tokens_are_mapped_and_billed_at_the_write_rate():
    response = _response()
    response.usage.input_tokens_details = SimpleNamespace(cached_tokens=1000, cache_write_tokens=3000)
    response.usage.input_tokens = 4200
    result = OpenAIStructuredLLM(api_key="k", client=StubSDK(response)).complete_json(MESSAGES, SCHEMA, "gpt-6.2-sol", 5.0)
    assert result.usage.cache_write_tokens == 3000 and result.usage.cached_input_tokens == 1000
    # 200 plain @ $2.00 + 3,000 written @ $2.50 + 1,000 read @ $0.10 + 300 out @ $10.00, per 1M
    assert estimate_cost_usd("gpt-6.2-sol", result.usage) == Decimal("0.011000")


def test_a_dated_snapshot_is_priced_as_its_alias():
    usage = Usage(input_tokens=1000, output_tokens=200)
    assert estimate_cost_usd("gpt-6.2-sol-2026-11-30", usage) == estimate_cost_usd("gpt-6.2-sol", usage)
    assert estimate_cost_usd("gpt-6.2-sol-preview", usage) is None


def test_missing_usage_is_zero_usage_not_a_crash():
    sdk = StubSDK(_response(usage=False))
    result = OpenAIStructuredLLM(api_key="k", client=sdk).complete_json(MESSAGES, SCHEMA, "m", 5.0)
    assert result.usage == Usage()


@pytest.mark.parametrize(
    "response, match",
    [
        (_response(status="incomplete"), "incomplete"),
        (
            _response(output=[SimpleNamespace(type="message", content=[SimpleNamespace(type="refusal")])]),
            "refused",
        ),
        (_response(text=""), "no output text"),
        (_response(text="not json"), "not JSON"),
        (_response(text="[1, 2]"), "not a JSON object"),
    ],
)
def test_a_bad_answer_is_an_ordinary_error_the_turn_counts_as_a_failed_attempt(response, match):
    adapter = OpenAIStructuredLLM(api_key="k", client=StubSDK(response))
    with pytest.raises(StructuredOutputError, match=match) as info:
        adapter.complete_json(MESSAGES, SCHEMA, "m", 5.0)
    assert not isinstance(info.value, llm.LLMProviderUnavailable)


def test_an_sdk_error_propagates_unchanged():
    adapter = OpenAIStructuredLLM(api_key="k", client=StubSDK(TimeoutError("slow")))
    with pytest.raises(TimeoutError):
        adapter.complete_json(MESSAGES, SCHEMA, "m", 5.0)


# ── the shared client ──────────────────────────────────────────────────────


def test_one_shared_client_with_no_sdk_retries_built_on_first_call(monkeypatch):
    built = []

    class FakeSDKClass:
        def __init__(self, **kwargs):
            built.append(kwargs)
            self.responses = StubSDK(_response(), _response(), _response())

    monkeypatch.setattr(openai_structured, "OpenAI", FakeSDKClass)
    monkeypatch.setattr(openai_structured, "_shared", None)
    first = OpenAIStructuredLLM(api_key="k1")
    second = OpenAIStructuredLLM(api_key="k1")
    assert built == []  # lazy: constructing an adapter builds nothing
    first.complete_json(MESSAGES, SCHEMA, "m", 1.0)
    second.complete_json(MESSAGES, SCHEMA, "m", 1.0)
    assert len(built) == 1
    assert {k: v for k, v in built[0].items() if k != "http_client"} == {"api_key": "k1", "max_retries": 0}
    OpenAIStructuredLLM(api_key="k2").complete_json(MESSAGES, SCHEMA, "m", 1.0)
    assert [b["api_key"] for b in built] == ["k1", "k2"]


def _local_address(http_client):
    return http_client._transport._pool._local_address


def test_the_shared_client_connects_over_ipv4_only(monkeypatch):
    # IPv6 connects to the API host time out on the dev machine (2026-12-08):
    # binding to 0.0.0.0 makes every socket AF_INET, so IPv6 is never tried.
    built = []

    class FakeSDKClass:
        def __init__(self, **kwargs):
            built.append(kwargs)
            self.responses = StubSDK(_response())

    monkeypatch.setattr(openai_structured, "OpenAI", FakeSDKClass)
    monkeypatch.setattr(openai_structured, "_shared", None)
    OpenAIStructuredLLM(api_key="k1").complete_json(MESSAGES, SCHEMA, "m", 3.0)
    (kwargs,) = built
    http_client = kwargs["http_client"]
    assert _local_address(http_client) == "0.0.0.0" == openai_structured.IPV4_LOCAL_ADDRESS
    assert kwargs["max_retries"] == 0
    # The SDK's own client defaults are kept; the per-call timeout still wins.
    assert http_client.follow_redirects is True
    assert http_client.timeout.connect == 5.0
    http_client.close()


def test_the_ipv4_client_is_a_real_sdk_http_client():
    from openai import DefaultHttpxClient

    http_client = openai_structured.ipv4_http_client()
    try:
        assert isinstance(http_client, DefaultHttpxClient)
        assert _local_address(http_client) == "0.0.0.0"
    finally:
        http_client.close()


# ── the seam ───────────────────────────────────────────────────────────────


def test_the_seam_without_a_key_raises_the_typed_failure():
    with pytest.raises(llm.LLMProviderUnavailable, match="OPENAI_API_KEY"):
        llm.get_structured_llm()


def test_the_seam_with_a_key_returns_the_adapter_without_sending_anything(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setattr(openai_structured, "_shared", None)
    adapter = llm.get_structured_llm()
    assert isinstance(adapter, OpenAIStructuredLLM)
    assert adapter._ledger is None
    assert openai_structured._shared is None  # no client built yet


def test_the_seam_without_the_sdk_raises_the_typed_failure(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setattr(openai_structured, "OpenAI", None)
    with pytest.raises(llm.LLMProviderUnavailable, match="SDK"):
        llm.get_structured_llm()


def test_the_seam_wires_the_ledger_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setenv(spend_ledger.LEDGER_PATH_VAR, str(tmp_path / "ledger.jsonl"))
    monkeypatch.setenv(spend_ledger.CAP_VAR, "40")
    adapter = llm.get_structured_llm()
    assert adapter._ledger.cap_usd == Decimal("40")


@pytest.mark.parametrize("cap", [None, "", "abc", "0", "-5", "NaN"])
def test_a_ledger_without_a_valid_cap_fails_closed_at_the_seam(monkeypatch, tmp_path, cap):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setenv(spend_ledger.LEDGER_PATH_VAR, str(tmp_path / "ledger.jsonl"))
    if cap is not None:
        monkeypatch.setenv(spend_ledger.CAP_VAR, cap)
    with pytest.raises(llm.LLMProviderUnavailable, match="SOLVERAH_LLM_SPEND_CAP_USD"):
        llm.get_structured_llm()


# ── strict-mode conformance ────────────────────────────────────────────────


def test_the_main_output_schema_conforms_to_strict_mode():
    assert strict_schema_problems(MAIN_OUTPUT_SCHEMA) == []


def test_the_safety_result_schema_conforms_to_strict_mode():
    from solverah.domain.reflection.safety import SAFETY_RESULT_SCHEMA

    assert strict_schema_problems(SAFETY_RESULT_SCHEMA) == []


def test_the_parser_accepts_what_the_strict_schema_allows():
    """The schema's nullable shapes (every field present, nulls and empty
    lists) are what a strict answer looks like; the parser must take them."""
    answer = main_output("Body.", question="What changed?", moves=("ask",), question_intent="what_changed")
    assert set(answer) == set(MAIN_OUTPUT_SCHEMA["required"])
    assert set(answer["state_updates"]) == set(MAIN_OUTPUT_SCHEMA["properties"]["state_updates"]["required"])
    parsed = parse_main_output(json.loads(json.dumps(answer)))
    assert parsed.question == "What changed?"


@pytest.mark.parametrize(
    "schema, problem",
    [
        ({"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}, "additionalProperties"),
        (
            {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string"}}, "required": []},
            "required",
        ),
        (
            {"type": "object", "additionalProperties": False, "required": ["a"],
             "properties": {"a": {"type": "string", "default": "x"}}},
            "unsupported keyword",
        ),
        ({"anyOf": [{"type": "object"}]}, "root"),
    ],
)
def test_the_checker_catches_each_strict_mode_violation(schema, problem):
    assert any(problem in p for p in strict_schema_problems(schema))

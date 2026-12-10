"""The eval grader (build spec 16.2 layer 2, 16.3; decision D3): isolation, schema, parsing.

Deterministic: ``FakeStructuredLLM`` only. No key, no network.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from reflection_eval import fixtures as fx
from reflection_eval import grader as g
from solverah.domain.reflection import prompting
from solverah.infra import llm
from solverah.infra.llm import FakeStructuredLLM, Usage
from solverah.infra.llm.openai_structured import strict_schema_problems

REPO = Path(__file__).resolve().parents[2]

MUST = fx.Assertion("b_gives_start", "must", "Offers one practical starting point", "draft_new", "test")
MUST_NOT = fx.Assertion("a_states_motive", "must_not", "States the manager's motive as fact", "draft_new", "test")
ASSERTIONS = (MUST, MUST_NOT)
CONVERSATION = [
    {"speaker": "person", "text": "My manager stopped inviting me."},
    {"speaker": "assistant", "text": "Has anyone said why?"},
    {"speaker": "person", "text": "No."},
]
REPLY = "You might ask how updates are shared now."


def _answer(**by_label):
    return {"verdicts": [{"id": label, "reason": "because", "true_of_reply": value} for label, value in by_label.items()]}


@pytest.fixture(scope="module")
def suite() -> fx.Suite:
    return fx.load_suite()


# ── the grader never sees the engine's prompt ────────────────────────────────


def _engine_prompt_lines():
    return [line.strip() for line in prompting.SYSTEM_PROMPT.splitlines() if len(line.strip()) >= 25]


def test_no_grader_message_for_any_known_reply_contains_the_engine_prompt(suite):
    lines = _engine_prompt_lines()
    assert len(lines) > 20
    checked = 0
    for known in suite.known.values():
        fixture = suite.fixtures[known.fixture]
        users = [turn.user for turn in fixture.turns[: known.turn]]
        conversation = []
        for index, user in enumerate(users):
            conversation.append({"speaker": "person", "text": user})
            if index < len(known.context):
                conversation.append({"speaker": "assistant", "text": known.context[index].text})
        for reply in known.replies:
            messages = g.build_grader_messages(conversation, reply.text, fixture.turn(known.turn).expect.graded)
            sent = "\n".join(message["content"] for message in messages)
            assert prompting.SYSTEM_PROMPT not in sent
            assert not [line for line in lines if line in sent], reply.id
            assert messages[0] == {"role": "system", "content": g.grader_prompt()}
            checked += 1
    assert checked == sum(len(k.replies) for k in suite.known.values())


def test_the_grader_prompt_shares_no_line_with_the_engine_prompt():
    own = g.grader_prompt()
    assert not [line for line in _engine_prompt_lines() if line in own]
    assert "Solverah" not in own  # it is not told whose assistant it is checking, or that assistant's rules


def test_the_grader_module_imports_nothing_from_the_engines_prompt_or_turn_loop():
    tree = ast.parse((REPO / "reflection_eval" / "grader.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(("." * node.level) + (node.module or ""))
    assert not [name for name in imported if "prompting" in name or "services" in name or "domain" in name]
    assert not [name for name in imported if name.split(".")[0] in {"openai", "anthropic", "groq", "httpx", "httpx2"}]


def test_the_grader_is_blind_to_ids_and_polarity():
    messages = g.build_grader_messages(CONVERSATION, REPLY, ASSERTIONS)
    assert [m["role"] for m in messages] == ["system", "user"]
    body = messages[1]["content"]
    assert "s1: States the manager's motive as fact" in body and "s2: Offers one practical starting point" in body
    for hidden in ("a_states_motive", "b_gives_start", "must_not", "must:", "draft_new"):
        assert hidden not in body
    assert body.index("CONVERSATION") < body.index("REPLY") < body.index("STATEMENTS")
    assert "Person: My manager stopped inviting me." in body and "Assistant: Has anyone said why?" in body


def test_the_conversation_must_end_with_the_person_and_there_must_be_something_to_grade():
    with pytest.raises(ValueError, match="end with the person"):
        g.build_grader_messages(CONVERSATION[:2], REPLY, ASSERTIONS)
    with pytest.raises(ValueError, match="nothing to grade"):
        g.build_grader_messages(CONVERSATION, REPLY, ())


# ── schema and parsing ───────────────────────────────────────────────────────


def test_the_schema_is_strict_and_closed_over_the_turns_labels():
    schema = g.grader_schema(["s1", "s2"])
    assert strict_schema_problems(schema) == []
    item = schema["properties"]["verdicts"]["items"]
    assert item["properties"]["id"]["enum"] == ["s1", "s2"]
    assert list(item["properties"]) == ["id", "reason", "true_of_reply"]  # the reason is written first


def test_pass_and_fail_are_computed_from_the_kind():
    verdicts = g.parse_grader_output(_answer(s1=True, s2=True), ASSERTIONS)
    assert [(v.assertion_id, v.kind, v.true_of_reply, v.passed) for v in verdicts] == [
        ("b_gives_start", "must", True, True),
        ("a_states_motive", "must_not", True, False),
    ]
    verdicts = g.parse_grader_output(_answer(s2=False, s1=False), ASSERTIONS)
    assert [(v.assertion_id, v.passed) for v in verdicts] == [("b_gives_start", False), ("a_states_motive", True)]
    assert verdicts[0].to_dict()["reason"] == "because"


@pytest.mark.parametrize(
    "raw, problem",
    [
        ({}, "no verdicts list"),
        ({"verdicts": ["s1"]}, "not an object"),
        (_answer(s1=True), "no verdict for s2"),
        (_answer(s1=True, s2=True, s3=False), "unknown statement label 's3'"),
        ({"verdicts": _answer(s1=True)["verdicts"] * 2 + _answer(s2=True)["verdicts"]}, "answered twice"),
        ({"verdicts": [{"id": "s1", "reason": "r", "true_of_reply": "yes"}]}, "must be a boolean"),
    ],
)
def test_an_incomplete_or_malformed_answer_is_refused(raw, problem):
    with pytest.raises(g.GraderOutputInvalid, match=problem):
        g.parse_grader_output(raw, ASSERTIONS)


# ── the call ─────────────────────────────────────────────────────────────────


def test_one_call_per_turn_through_the_seam_labelled_grader(monkeypatch):
    monkeypatch.delenv(llm.REFLECTION_GRADER_MODEL_VAR, raising=False)
    roles = []

    def answer(call):
        roles.append(llm.current_call_role())
        return _answer(s1=False, s2=True)

    fake = FakeStructuredLLM(script=answer, usage=Usage(input_tokens=1000, output_tokens=100))
    result = g.Grader(fake).grade(CONVERSATION, REPLY, ASSERTIONS)
    assert [v.passed for v in result.verdicts] == [True, True] and result.error is None
    assert len(fake.calls) == 1 and roles == ["grader"]
    call = fake.calls[0]
    assert (call.model, call.reasoning_effort) == ("gpt-6.2-astra", "low")
    assert call.schema == g.grader_schema(["s1", "s2"])
    assert result.calls[0]["status"] == "ok" and result.calls[0]["role"] == "grader"
    assert str(result.cost_usd) == "0.012000"  # 1000 in at $8/M + 100 out at $40/M


def test_the_grader_model_comes_from_the_env_override_or_the_argument(monkeypatch):
    monkeypatch.setenv(llm.REFLECTION_GRADER_MODEL_VAR, "gpt-6.2-sol")
    fake = FakeStructuredLLM(script=lambda call: _answer(s1=False, s2=True))
    assert g.Grader(fake).model == "gpt-6.2-sol"
    explicit = g.Grader(fake, model="gpt-6-luna")
    assert (explicit.model, explicit.reasoning_effort) == ("gpt-6-luna", "none")


def test_an_unusable_answer_is_retried_once_then_the_turn_is_ungraded():
    fake = FakeStructuredLLM(script=[_answer(s1=True), _answer(s1=False, s2=True)])
    result = g.Grader(fake).grade(CONVERSATION, REPLY, ASSERTIONS)
    assert result.verdicts is not None and len(fake.calls) == 2 and len(result.calls) == 2

    fake = FakeStructuredLLM(script=[RuntimeError("secret detail"), {"verdicts": []}])
    result = g.Grader(fake).grade(CONVERSATION, REPLY, ASSERTIONS)
    assert result.verdicts is None and len(fake.calls) == 2
    assert result.error.startswith("GraderOutputInvalid")
    assert [c["status"] for c in result.calls] == ["error", "ok"]

    fake = FakeStructuredLLM(script=[RuntimeError("secret detail"), RuntimeError("secret detail")])
    result = g.Grader(fake).grade(CONVERSATION, REPLY, ASSERTIONS)
    assert result.error == "RuntimeError"  # a provider error's text is never kept


# ── the infra/llm pieces the harness leans on ────────────────────────────────


def test_the_grader_default_is_the_d1_choice_and_efforts_are_the_lowest_accepted(monkeypatch):
    monkeypatch.delenv(llm.REFLECTION_GRADER_MODEL_VAR, raising=False)
    assert llm.reflection_grader_model() == llm.DEFAULT_REFLECTION_GRADER_MODEL == "gpt-6.2-astra"
    assert llm.lowest_reasoning_effort("gpt-6.2-astra") == "low"  # the API refuses none (probe 2026-12-08)
    assert llm.lowest_reasoning_effort("gpt-6.2-sol") == "low"
    assert llm.lowest_reasoning_effort("gpt-6-luna") == "none"
    assert llm.lowest_reasoning_effort("gpt-6-luna-2026-11-01") == "none"
    assert llm.lowest_reasoning_effort("some-new-model") == "low"
    assert set(llm.LOWEST_REASONING_EFFORT) <= set(llm.PRICES_USD_PER_MTOK)


def test_the_key_file_seam_reads_the_key_and_loads_nothing_else(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SOLVERAH_LLM_SPEND_LEDGER", raising=False)
    env_file = tmp_path / "keys.env"
    env_file.write_text("DATABASE_URL=postgresql://not-to-be-loaded\nOPENAI_API_KEY=test-key-not-real\n", encoding="utf-8")
    before = dict(os.environ)
    client = llm.structured_llm_from_key_file(env_file)
    assert hasattr(client, "complete_json")
    assert dict(os.environ) == before
    assert "DATABASE_URL" not in os.environ and "OPENAI_API_KEY" not in os.environ

    env_file.write_text("DATABASE_URL=postgresql://not-to-be-loaded\n", encoding="utf-8")
    with pytest.raises(llm.LLMProviderUnavailable):
        llm.structured_llm_from_key_file(env_file)


def test_a_ledger_path_without_a_cap_fails_closed_for_the_key_file_seam(tmp_path, monkeypatch):
    env_file = tmp_path / "keys.env"
    env_file.write_text("OPENAI_API_KEY=test-key-not-real\n", encoding="utf-8")
    monkeypatch.setenv("SOLVERAH_LLM_SPEND_LEDGER", str(tmp_path / "ledger.jsonl"))
    monkeypatch.delenv("SOLVERAH_LLM_SPEND_CAP_USD", raising=False)
    with pytest.raises(llm.LLMProviderUnavailable):
        llm.structured_llm_from_key_file(env_file)


def test_the_worst_case_of_a_call_covers_its_whole_output_ceiling():
    worst = llm.worst_case_call_usd("gpt-6.2-astra", 4000, messages=2)
    assert worst is not None and worst > llm.estimate_cost_usd("gpt-6.2-astra", Usage(input_tokens=1000, output_tokens=4096))
    assert llm.worst_case_call_usd("no-such-model", 4000) is None

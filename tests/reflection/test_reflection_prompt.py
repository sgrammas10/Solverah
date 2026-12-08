"""The main-call prompt (Appendix A) and scenario retrieval (spec 7.1, 10.1, 21.7).

Pure: no database, no provider. The shipped data files are read only where a
test is about the shipped content (the E4-11 exclusion).
"""

from __future__ import annotations

import json
import re

import pytest

from reflection_support import write_data_files
from solverah.domain.reflection import library, prompting
from solverah.domain.reflection.state import new_state

PROVIDER_NAMES = re.compile(r"openai|gpt-|chatgpt|anthropic|claude|groq", re.IGNORECASE)

E4_11_FORBIDDEN = "hasn’t given you a reason to believe your position"

SCENARIOS = """
    scenarios:
      - id: T-01
        entry: ge4
        parent: null
        title: Manager takes credit for my work
        situation_tag: tag_one
        key_distinction: Recognition versus intent
        response_rule: null
        practical_start: start one
        practical_start_status: draft_new
        do_not: [Do not assume motive]
        notes: ["Package employee entry: my manager presents my work as his own"]
        gaps: []
        status: draft_new
        source: test
        examples:
          - {kind: closing, status: draft_new, source: test, text: "closing one"}
      - id: T-02
        entry: ge4
        parent: null
        title: Feeling excluded from meetings
        situation_tag: null
        key_distinction: Changed access versus intent
        response_rule: null
        practical_start: start two
        practical_start_status: draft_new
        do_not: []
        notes: []
        gaps: []
        status: draft_new
        source: test
        examples:
          - {kind: closing, status: draft_new, source: test, text: "closing two"}
          - kind: closing
            status: draft_new
            source: test
            text: "THIS EXAMPLE MUST NOT BE RETRIEVED"
            retrieve: false
            retrieve_note: conflicts with a rule
      - id: T-03
        entry: ge4
        parent: null
        title: Getting a new manager
        situation_tag: null
        key_distinction: Old experience versus new
        response_rule: null
        practical_start: start three
        practical_start_status: draft_new
        do_not: []
        notes: []
        gaps: []
        status: draft_new
        source: test
        examples: []
      - id: T-04
        entry: ge4
        parent: null
        title: Layoff rumors
        situation_tag: null
        key_distinction: Rumor versus announcement
        response_rule: null
        practical_start: start four
        practical_start_status: draft_new
        do_not: []
        notes: []
        gaps: []
        status: draft_new
        source: test
        examples: []
      - id: T-05
        entry: ge5
        parent: null
        title: Evaluating an offer
        situation_tag: null
        key_distinction: Offer terms
        response_rule: null
        practical_start: start five
        practical_start_status: draft_new
        do_not: []
        notes: []
        gaps: []
        status: draft_new
        source: test
        examples: []
"""

TAGS = """
    tags:
      - {tag: tag_one, scenarios: [T-01], shared_reasoning: shared r, shared_start: shared s, shared_must_not: [shared m], status: derived, source: test}
"""

ACTIVITIES = """
    activities:
      - {id: built_one, name: Built Thing, entries: [ge4], trigger: t1, built: true, help_mode: yes, help_in_conversation: h1, status: derived, source: test}
      - {id: unbuilt_one, name: Secret Unbuilt Name, entries: [ge4, ge5], trigger: t2, built: false, help_mode: yes, help_in_conversation: h2, status: derived, source: test}
      - {id: other_entry, name: Elsewhere, entries: [ge5], trigger: t3, built: false, help_mode: yes, help_in_conversation: h3, status: derived, source: test}
"""


@pytest.fixture()
def config(tmp_path):
    return library.load_config(
        write_data_files(
            tmp_path / "data",
            {"scenarios.yaml": SCENARIOS, "situation_tags.yaml": TAGS, "activities.yaml": ACTIVITIES},
        )
    )


def _state(entry="ge4", hypotheses=()):
    state = new_state("00000000-0000-0000-0000-000000000000", entry)
    state["scenario_hypotheses"] = [{"scenario_id": s, "weight": w} for s, w in hypotheses]
    return state


def _messages(config, state, **kwargs):
    retrieved = library.retrieve_scenarios(config, state, kwargs.pop("query", ""))
    entry = state.get("entry_id")
    return prompting.build_main_messages(
        state=state,
        history=kwargs.pop("history", [{"user_text": "first words", "reply": "a reply"}]),
        user_text=kwargs.pop("user_text", "new message"),
        entry_label="A difficult situation at work.",
        scenarios=prompting.scenario_records(retrieved, config.situation_tags),
        index=prompting.scenario_index(library.entry_scenarios(config, entry)),
        activities=prompting.activity_rows(library.allowed_activities(config, entry)),
        question_intents=list(config.question_intents.values()),
        **kwargs,
    )


def _block(messages, title):
    (content,) = [m["content"] for m in messages if m["content"].startswith(title)]
    return json.loads(content.splitlines()[-1])


# ── assembly ───────────────────────────────────────────────────────────────


def test_messages_run_static_first_then_state_then_conversation_then_instructions(config):
    messages = _messages(config, _state(), instructions=["RERUN INSTRUCTION"])
    assert messages[0] == {"role": "system", "content": prompting.SYSTEM_PROMPT}
    assert messages[1]["content"].startswith("REFERENCE (")
    assert messages[2]["content"].startswith("ENTRY (")
    assert messages[3]["content"].startswith("SCENARIO RECORDS (")
    assert messages[4]["content"].startswith("STATE (")
    assert [m["role"] for m in messages[5:]] == ["user", "assistant", "user", "system"]
    assert messages[5]["content"] == "first words"
    assert messages[7]["content"] == "new message"
    assert messages[-1]["content"] == "RERUN INSTRUCTION"


def test_cache_breakpoints_close_the_reference_entry_and_records_blocks_only(config):
    messages = _messages(config, _state(), instructions=["RERUN INSTRUCTION"])
    marked = [i for i, m in enumerate(messages) if m.get("cache_breakpoint")]
    assert marked == [1, 2, 3]
    assert all(m["cache_breakpoint"] is True for m in messages if "cache_breakpoint" in m)


def test_the_first_two_blocks_are_byte_identical_across_every_entry(config):
    # The prefix every call of every entry shares: nothing entry-specific in it.
    ge4 = _messages(config, _state("ge4"), user_text="a")
    ge5 = _messages(config, _state("ge5", hypotheses=[("T-05", 0.9)]), user_text="b", history=[])
    other = _messages(config, _state("other"), user_text="c", first_text="it started")
    assert ge4[:2] == ge5[:2] == other[:2]
    assert ge4[2] != ge5[2]  # the entry block is where entries part


def test_the_first_three_blocks_are_byte_identical_across_conversations_of_one_entry(config):
    one = _messages(config, _state(), user_text="a")
    two = _messages(config, _state(hypotheses=[("T-02", 0.9)]), user_text="b", history=[], first_text="x")
    assert one[:3] == two[:3]
    assert one[3] != two[3]  # different records


def test_the_scenario_records_block_holds_across_turns_while_the_hypotheses_hold(config):
    state = _state(hypotheses=[("T-01", 0.8)])
    turn_one = _messages(config, state, user_text="a", history=[])
    state_two = dict(state, turn=2, evidence=[{"id": "ev1", "text": "x", "category": "observed", "source": "self", "turn": 1}])
    turn_two = _messages(config, state_two, user_text="b", history=[{"user_text": "a", "reply": "r"}])
    assert turn_one[:4] == turn_two[:4]
    assert turn_one[4] != turn_two[4]  # STATE moves every turn


def test_the_system_prompt_keeps_every_appendix_a_rule():
    prompt = prompting.SYSTEM_PROMPT
    for rule in [
        "answer it in your first sentence",
        "Do not add a question",
        "Never state a fear, an interpretation, a rumor, a promise",
        "Tell the person to stay, leave, accept, decline or confront anyone",
        "Do not say there is no evidence of risk",
        "Ask more than one question",
        "Bring up faith, family, values or money unless the person did",
        "Name a product feature, a tool or a membership unless the activity list",
        "Write a phone number, a web address or an organization's name",
        "Assume that talking to the manager is safe",
        "Do not defend your earlier reading",
        "They are not scripts",
        "Return only the JSON object described in the schema.",
    ]:
        assert rule in prompt, rule


def test_the_claims_bullet_matches_the_amended_v3_definitions():
    prompt = " ".join(prompting.SYSTEM_PROMPT.split())
    assert "fact (only what the person directly observed or experienced)" in prompt
    assert (
        "attributed (a claim stated as someone's own account, view or worry, such as "
        "\"You're nervous that...\" or \"Your manager told you...\")"
    ) in prompt
    assert "possibility (your own suggestion) or unknown (what isn't known)" in prompt
    assert "attributed (what someone told them)" not in prompt


def test_the_prompt_says_the_persons_own_account_is_never_reported():
    # Spec 6.2, ruling 2026-12-08: the model labelled the person's own words
    # reported/self in four of twelve wave 2 scenarios.
    prompt = " ".join(prompting.SYSTEM_PROMPT.split())
    assert (
        "The person's own account is observed (what they saw or experienced), interpretation (their "
        "reading of it), concern (an outcome they fear) or unknown. It is never reported: reported is "
        "only for what someone else told them, with that person as the source."
    ) in prompt
    assert "A reported item's source is the person who told them, never \"self\"." in prompt


def test_no_provider_name_appears_anywhere_in_the_prompt(config):
    messages = _messages(config, _state(hypotheses=[("T-01", 0.8)]))
    for message in messages:
        assert not PROVIDER_NAMES.search(message["content"]), message["content"][:80]


def test_retrieved_records_are_labelled_examples_not_scripts(config):
    messages = _messages(config, _state(hypotheses=[("T-01", 0.8)]))
    assert prompting.EXAMPLES_LABEL in messages[3]["content"]
    assert "examples, not scripts" in prompting.EXAMPLES_LABEL
    (record,) = _block(messages, "SCENARIO RECORDS (")["scenario_records"]
    assert record["id"] == "T-01"
    assert record["examples"] == [{"kind": "closing", "text": "closing one"}]
    assert record["do_not"] == ["Do not assume motive"]
    assert record["situation"]["shared_must_not"] == ["shared m"]
    # Bookkeeping stays out: a note can quote text the engine must not repeat.
    assert "notes" not in record and "source" not in record and "status" not in record


def test_the_reference_block_lists_intents_and_the_entry_block_the_index_and_activities(config):
    messages = _messages(config, _state())
    reference = _block(messages, "REFERENCE (")
    assert list(reference) == ["question_intents"]
    assert [i["id"] for i in reference["question_intents"]] == ["open_situation", "what_changed"]
    entry = _block(messages, "ENTRY (")
    assert entry["entry"] == {"id": "ge4", "label": "A difficult situation at work."}
    assert [s["id"] for s in entry["scenario_index"]] == ["T-01", "T-02", "T-03", "T-04"]
    assert [a["id"] for a in entry["activities"]] == ["built_one", "unbuilt_one"]


def test_an_unbuilt_activity_is_sent_without_its_name(config):
    messages = _messages(config, _state())
    rows = {a["id"]: a for a in _block(messages, "ENTRY (")["activities"]}
    assert rows["built_one"]["name"] == "Built Thing"
    assert "name" not in rows["unbuilt_one"]
    assert all("Secret Unbuilt Name" not in m["content"] for m in messages)


def test_the_state_block_carries_state_without_the_session_id(config):
    state = _state()
    state["evidence"] = [{"id": "ev1", "text": "x", "category": "observed", "source": "self", "turn": 1}]
    block = _block(_messages(config, state), "STATE (")
    assert block["state"]["evidence"][0]["id"] == "ev1"
    assert "session_id" not in block["state"]


def test_first_text_appears_with_the_scenario_records_when_given(config):
    messages = _messages(config, _state(), first_text="it started in March")
    assert _block(messages, "SCENARIO RECORDS (")["first_text"] == "it started in March"
    assert "it started in March" not in messages[2]["content"]  # the entry block stays per-entry


# ── retrieval ──────────────────────────────────────────────────────────────


def test_retrieval_takes_the_top_three_hypotheses_in_order(config):
    state = _state(hypotheses=[("T-04", 0.9), ("T-02", 0.7), ("NOPE", 0.6), ("T-01", 0.5), ("T-03", 0.4)])
    assert [s.id for s in library.retrieve_scenarios(config, state, "")] == ["T-04", "T-02", "T-01"]


def test_with_no_hypothesis_retrieval_falls_back_to_keywords_within_the_entry(config):
    found = library.retrieve_scenarios(config, _state(), "I keep being left out, excluded from the meetings")
    assert [s.id for s in found] == ["T-02"]
    # A word from another entry's scenario does not pull it into a ge4 conversation.
    assert library.retrieve_scenarios(config, _state(), "an offer to evaluate") == []


def test_keyword_fallback_uses_notes_and_returns_nothing_rather_than_guessing(config):
    assert [s.id for s in library.retrieve_scenarios(config, _state(), "he presents it as his own")] == ["T-01"]
    assert library.retrieve_scenarios(config, _state(), "hello there") == []


def test_the_other_entry_draws_on_the_whole_library(config):
    state = _state(entry="other")
    assert [s.id for s in library.retrieve_scenarios(config, state, "evaluating an offer")] == ["T-05"]
    assert len(library.entry_scenarios(config, "other")) == 5
    assert library.allowed_activities(config, "other") == []


def test_an_example_marked_retrieve_false_is_never_sent(config):
    messages = _messages(config, _state(hypotheses=[("T-02", 0.9)]))
    assert all("THIS EXAMPLE MUST NOT BE RETRIEVED" not in m["content"] for m in messages)
    assert config.scenarios["T-02"].examples[1].retrieve is False  # still in the library


def test_retrieve_false_without_a_note_is_refused(tmp_path):
    text = SCENARIOS.replace("            retrieve_note: conflicts with a rule\n", "")
    with pytest.raises(library.ReflectionDataError, match="retrieve_note"):
        library.load_scenarios(write_data_files(tmp_path / "d", {"scenarios.yaml": text}))


def test_retrieve_must_be_a_boolean(tmp_path):
    text = SCENARIOS.replace("retrieve: false", "retrieve: maybe")
    with pytest.raises(library.ReflectionDataError, match="retrieve"):
        library.load_scenarios(write_data_files(tmp_path / "d", {"scenarios.yaml": text}))


# ── the shipped library (spec 21.7) ────────────────────────────────────────


def test_the_e4_11_closing_is_kept_in_the_library_but_out_of_retrieval():
    shipped = library.load_config()
    e4_11 = shipped.scenarios["E4-11"]
    closing = [e for e in e4_11.examples if e.kind == "closing"]
    assert len(closing) == 1 and E4_11_FORBIDDEN in closing[0].text  # text not deleted
    assert closing[0].retrieve is False and "C5" in closing[0].retrieve_note
    state = _state(hypotheses=[("E4-11", 0.9)])
    messages = _messages(shipped, state)
    assert all(E4_11_FORBIDDEN not in m["content"] for m in messages)
    record = _block(messages, "SCENARIO RECORDS (")["scenario_records"][0]
    assert record["id"] == "E4-11" and [e["kind"] for e in record["examples"]] == ["understanding_check"]


def test_only_the_e4_11_closing_is_excluded_in_the_shipped_library():
    shipped = library.load_config()
    excluded = [(s.id, e.kind) for s in shipped.scenarios.values() for e in s.examples if not e.retrieve]
    assert excluded == [("E4-11", "closing")]

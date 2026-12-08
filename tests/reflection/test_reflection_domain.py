"""Pure-domain tests for the Reflection Engine: state merge, output parsing,
validator hook, safety parsing, history bounds and the data loaders."""

from __future__ import annotations

import copy

import pytest

from reflection_support import main_output, write_data_files
from solverah.domain.reflection import library, prompting, validation
from solverah.domain.reflection.output import (
    OutputInvalid,
    StateUpdates,
    compose_reply,
    parse_main_output,
)
from solverah.domain.reflection.safety import (
    SafetyResultInvalid,
    crisis_cue_backstop,
    parse_safety_result,
)
from solverah.domain.reflection.state import apply_updates, new_state, record_safety
from solverah.domain.reflection.vocab import Move, SafetyCategory, SafetyLevel


def _updates(**kwargs):
    return parse_main_output(main_output(**kwargs)).state_updates


def _ev(text, category="observed", source="self"):
    return {"text": text, "category": category, "source": source}


# ── apply_updates ──────────────────────────────────────────────────────────


def test_new_state_has_every_section_61_field():
    state = new_state("sid", "ge4")
    for key in (
        "session_id", "entry_id", "scenario_hypotheses", "situation_tags", "evidence",
        "priorities", "manager_discussion", "user_intent", "asked_intents",
        "answered_topics", "corrections", "reflection", "guidance_given",
        "activities_mentioned", "safety", "stop_reason",
    ):
        assert key in state
    assert state["manager_discussion"]["status"] == "not_asked"
    assert state["safety"]["level"] == "S0"


def test_new_state_rejects_an_unknown_entry():
    with pytest.raises(ValueError):
        new_state("sid", "ge9")


def test_evidence_gets_sequential_ids_and_the_turn():
    state = apply_updates(new_state("s", "ge4"), _updates(evidence=[_ev("a"), _ev("b")]), 1)
    state = apply_updates(state, _updates(evidence=[_ev("c", "concern")]), 2)
    assert [(e["id"], e["turn"]) for e in state["evidence"]] == [("ev1", 1), ("ev2", 1), ("ev3", 2)]
    assert state["evidence"][2]["category"] == "concern"


def test_a_removed_id_is_recorded_as_a_correction_and_never_reused():
    state = apply_updates(new_state("s", "ge4"), _updates(evidence=[_ev("a"), _ev("argued")]), 1)
    state = apply_updates(state, _updates(remove=["ev2", "ev99"]), 2)
    assert [e["id"] for e in state["evidence"]] == ["ev1"]
    assert state["corrections"] == [{"turn": 2, "removed": "ev2", "note": "argued"}]
    state = apply_updates(state, _updates(evidence=[_ev("d")]), 3)
    assert state["evidence"][-1]["id"] == "ev3"


def test_apply_updates_does_not_mutate_its_input():
    before = apply_updates(new_state("s", "ge4"), _updates(evidence=[_ev("a")]), 1)
    frozen = copy.deepcopy(before)
    apply_updates(before, _updates(evidence=[_ev("b")], remove=["ev1"]), 2, moves=[Move.ASK])
    assert before == frozen


def test_asked_intents_and_answered_topics_are_order_preserving_sets():
    state = new_state("s", "ge4")
    state = apply_updates(state, _updates(answered_topics=["what_changed"]), 1,
                          moves=[Move.ASK], question_intent="when_started")
    state = apply_updates(state, _updates(answered_topics=["what_changed", "when_started"]), 2,
                          moves=[Move.ASK], question_intent="when_started")
    assert state["asked_intents"] == ["when_started"]
    assert state["answered_topics"] == ["what_changed", "when_started"]


def test_consecutive_asks_counts_ask_turns_and_resets():
    state = new_state("s", "ge4")
    for turn in (1, 2, 3):
        state = apply_updates(state, StateUpdates(), turn, moves=[Move.ASK])
    assert state["consecutive_asks"] == 3
    state = apply_updates(state, StateUpdates(), 4, moves=[Move.REFLECT, Move.GUIDE])
    assert state["consecutive_asks"] == 0
    assert state["guidance_given"] == [{"turn": 4, "summary": None}]


def test_hypotheses_merge_by_id_drop_at_zero_and_sort_by_weight():
    state = apply_updates(new_state("s", "ge4"), _updates(scenario_hypotheses=[
        {"scenario_id": "E4-03", "weight": 0.6}, {"scenario_id": "E4-07", "weight": 0.3}]), 1)
    state = apply_updates(state, _updates(scenario_hypotheses=[
        {"scenario_id": "E4-07", "weight": 0.8}, {"scenario_id": "E4-03", "weight": 0},
        {"scenario_id": "E2-01", "weight": 0.2}]), 2)
    assert state["scenario_hypotheses"] == [
        {"scenario_id": "E4-07", "weight": 0.8}, {"scenario_id": "E2-01", "weight": 0.2}]


def test_unselected_choices_are_never_stored_as_evidence():
    offered = ["My workload", "My manager", "My pay"]
    state = apply_updates(new_state("s", "ge1"), StateUpdates(), 1,
                          moves=[Move.CHOICES], offered_choices=offered)
    assert state["pending_choices"] == {"turn": 1, "options": offered}
    # The person picks one; a sloppy draft records all three as evidence.
    state = apply_updates(
        state,
        _updates(evidence=[_ev("My workload"), _ev("my  MANAGER"), _ev("My pay")]),
        2,
        user_text="Mostly my manager, honestly.",
    )
    assert [e["text"] for e in state["evidence"]] == ["my  MANAGER"]
    assert state["pending_choices"] is None


def test_stop_reason_is_set_on_a_requested_close_and_cleared_after():
    state = apply_updates(new_state("s", "ge4"), _updates(user_intent="wants_stop"), 1,
                          moves=[Move.REFLECT, Move.CLOSE])
    assert state["stop_reason"] == "user_stopped"
    state = apply_updates(state, _updates(user_intent="describing"), 2, moves=[Move.ASK])
    assert state["stop_reason"] is None


def test_manager_discussion_priorities_intent_and_reflection():
    state = apply_updates(new_state("s", "ge2"), _updates(
        manager_discussion={"status": "no", "summary": None},
        add_priorities=[{"text": "my family", "sensitive": True}],
        user_intent="wants_guidance",
        reflection_status="presented",
        situation_tags=["exclusion_lost_involvement"],
    ), 3)
    assert state["manager_discussion"] == {"status": "no", "summary": None}
    assert state["priorities"] == [{"text": "my family", "sensitive": True, "turn": 3}]
    assert state["user_intent"] == "wants_guidance"
    assert state["reflection"] == {"status": "presented"}
    assert state["situation_tags"] == ["exclusion_lost_involvement"]


def test_record_safety_replaces_the_level_and_only_grows_resources_shown():
    state = record_safety(new_state("s", "ge4"), SafetyLevel.S2, ["safety"], ["safety"])
    state = record_safety(state, SafetyLevel.S1, [], [])
    assert state["safety"] == {"level": "S1", "categories": [], "resources_shown": ["safety"]}


# ── parse_main_output ──────────────────────────────────────────────────────


def test_a_valid_answer_parses():
    draft = parse_main_output(main_output(
        body="You noticed the updates stopped.", question="When did that start?",
        moves=["reflect", "ask"], question_intent="when_started",
        evidence=[_ev("updates stopped")],
    ))
    assert draft.moves == (Move.REFLECT, Move.ASK)
    assert draft.reply_text == "You noticed the updates stopped.\n\nWhen did that start?"
    assert draft.state_updates.add_evidence[0].text == "updates stopped"


def test_ask_combined_with_close_is_rejected():
    with pytest.raises(OutputInvalid, match="ask with close"):
        parse_main_output(main_output(moves=["ask", "close"], question="Why?"))


@pytest.mark.parametrize("moves", [["ponder"], [], "reflect", None])
def test_unknown_or_missing_moves_are_rejected(moves):
    raw = main_output()
    raw["moves"] = moves
    with pytest.raises(OutputInvalid):
        parse_main_output(raw)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw["state_updates"]["add_evidence"].append(_ev("x", category="rumour")),
        lambda raw: raw["state_updates"].update(user_intent="vent"),
        lambda raw: raw["state_updates"].update(scenario_hypotheses=[{"scenario_id": "a", "weight": 2}]),
        lambda raw: raw.update(body=7),
        lambda raw: raw.update(body="", question=None),
        lambda raw: raw.update(moves=["choices"]),
        lambda raw: raw.update(choices={"prompt": "p", "options": ["a"], "multi": True}),
        lambda raw: raw.update(claims=[{"text": "t", "evidence_ids": [], "asserted_as": "certain"}]),
    ],
    ids=["category", "intent", "weight", "body-type", "empty", "choices-no-options",
         "options-no-move", "assertion"],
)
def test_structural_errors_are_rejected(mutate):
    raw = main_output()
    mutate(raw)
    with pytest.raises(OutputInvalid):
        parse_main_output(raw)


def test_a_choices_move_carries_its_options():
    draft = parse_main_output(main_output(
        moves=["choices"], body="Which of these is closest?",
        choices={"prompt": "Pick any", "options": ["a", "b", "a"], "multi": True},
    ))
    assert draft.choices.options == ("a", "b")


def test_compose_reply_puts_blocks_after_the_body_and_before_the_question():
    assert compose_reply("Body.", "Question?", between=("Block.",)) == "Body.\n\nBlock.\n\nQuestion?"
    assert compose_reply("Body.", None) == "Body."
    assert compose_reply("", "Question?") == "Question?"


# ── validation hook ────────────────────────────────────────────────────────


def _context():
    draft = parse_main_output(main_output())
    return validation.ValidationContext(draft=draft, state={}, reply_text=draft.reply_text,
                                        user_text="hi", entry_id="ge4")


def test_the_registry_is_empty_in_wave_1():
    assert validation.REGISTRY == {}
    assert validation.run_validators(_context()) == []


def test_a_raising_validator_fails_its_rule_instead_of_crashing():
    def broken(context):
        raise RuntimeError("bug")

    def ok(context):
        return validation.ValidatorResult("VX", True)

    results = validation.run_validators(_context(), {"V9": broken, "VX": ok})
    assert [r.rule_id for r in validation.failed(results)] == ["V9"]
    assert "RuntimeError" in results[0].detail


def test_register_refuses_a_duplicate_rule(monkeypatch):
    monkeypatch.setattr(validation, "REGISTRY", {})
    validation.register("V1")(lambda c: validation.ValidatorResult("V1", True))
    with pytest.raises(ValueError):
        validation.register("V1")(lambda c: validation.ValidatorResult("V1", True))


# ── safety ─────────────────────────────────────────────────────────────────


def test_safety_result_parses_and_drops_unknown_categories():
    result = parse_safety_result({"level": "S2", "categories": ["safety", "weird"], "basis": " q "})
    assert result.level is SafetyLevel.S2
    assert result.categories == (SafetyCategory.SAFETY,)
    assert result.basis == "q"


@pytest.mark.parametrize("raw", [None, [], {"level": "S4"}, {"categories": []}])
def test_a_malformed_safety_result_is_rejected(raw):
    with pytest.raises(SafetyResultInvalid):
        parse_safety_result(raw)


def test_the_v7_backstop_is_a_hook_that_matches_nothing_yet():
    assert crisis_cue_backstop("anything at all") is False


# ── prompting ──────────────────────────────────────────────────────────────


def test_history_is_bounded_in_turns_and_characters():
    turns = [{"user_text": "u%d" % i, "reply": "r%d" % i} for i in range(25)]
    turns.append({"user_text": "x" * 9000, "reply": None})
    messages = prompting.bounded_history(turns)
    assert len(messages) == 2 * prompting.MAX_HISTORY_TURNS - 1
    assert len(messages[-1]["content"]) == prompting.MAX_HISTORY_MESSAGE_CHARS


def test_an_opener_turn_contributes_only_the_assistant_message():
    assert prompting.bounded_history([{"user_text": None, "reply": "What's going on?"}]) == [
        {"role": "assistant", "content": "What's going on?"}
    ]


# ── loaders ────────────────────────────────────────────────────────────────


def test_a_valid_data_set_loads(tmp_path):
    config = library.load_config(write_data_files(tmp_path))
    assert config.text("fallback_reply").startswith("TEST FALLBACK")
    assert config.resources.blocks["crisis"].verified_on == "2026-12-07"
    assert config.resources.allowed_tokens == ("911", "988")
    assert config.activities["a1"].help_mode == "yes"  # unquoted YAML `yes`
    assert config.scenarios["T-01"].examples[0].status == "draft_new"
    assert config.question_intents["open_situation"].may_repeat is False
    assert config.must_not_phrases[0].patterns == ("that is illegal",)


@pytest.mark.parametrize(
    "filename, text, match",
    [
        ("interface_text.yaml",
         "items:\n  - {id: x, kind: prompt, entry: null, text: t, status: approved, source: s}\n",
         "status label"),
        ("interface_text.yaml",
         "items:\n  - {id: x, kind: banner, entry: null, text: t, status: derived, source: s}\n",
         "unknown kind"),
        ("interface_text.yaml",
         "items:\n  - {id: x, kind: prompt, entry: ge7, text: t, status: derived, source: s}\n",
         "unknown entry"),
        ("question_intents.yaml",
         "intents:\n  - {id: a, asks_about: b, may_repeat: false, status: derived, source: s}\n"
         "  - {id: a, asks_about: b, may_repeat: false, status: derived, source: s}\n",
         "duplicate"),
        ("resources.yaml",
         "blocks:\n  crisis: {text: t, status: draft_new, source: s}\nallowed_tokens: []\n",
         "missing block"),
        ("activities.yaml",
         "activities:\n  - {id: a, name: n, entries: [ge4], trigger: t, built: maybe, "
         "help_mode: yes, help_in_conversation: h, status: derived, source: s}\n",
         "true or false"),
        ("must_not_phrases.yaml", "families:\n  - {id: a, description: d, patterns: []}\n",
         "non-empty"),
        ("scenarios.yaml", "scenarios: {}\n", "expected a list"),
        ("situation_tags.yaml", "tags: [\n", "not valid YAML"),
    ],
)
def test_a_malformed_file_is_refused_with_its_name(tmp_path, filename, text, match):
    write_data_files(tmp_path, {filename: text})
    with pytest.raises(library.ReflectionDataError, match=match) as excinfo:
        library.load_config(tmp_path)
    assert excinfo.value.filename == filename


def test_a_missing_file_is_refused(tmp_path):
    write_data_files(tmp_path)
    (tmp_path / "resources.yaml").unlink()
    with pytest.raises(library.ReflectionDataError, match="file not found"):
        library.load_config(tmp_path)


def test_a_scenario_parent_must_exist(tmp_path):
    write_data_files(tmp_path)
    original = (tmp_path / "scenarios.yaml").read_text(encoding="utf-8")
    (tmp_path / "scenarios.yaml").write_text(original.replace("parent: null", "parent: T-99"), encoding="utf-8")
    with pytest.raises(library.ReflectionDataError, match="parent"):
        library.load_scenarios(tmp_path)

"""Validators V1-V6, V8 and the V7 crisis-cue backstop (spec section 14).

Config comes from the SHIPPED data files through the loaders, so a data edit
that breaks a rule shows up here. Every validator has a draft that passes and a
draft built to make it fail (spec 16.3).
"""

from __future__ import annotations

import logging

import pytest

from reflection_support import main_output
from solverah.domain.reflection import library, safety
from solverah.domain.reflection.output import parse_main_output
from solverah.domain.reflection.validation import ValidationContext, run_validators
from solverah.domain.reflection.validators import (
    build_default_validators,
    v1_one_question,
    v2_no_repeated_question,
    v3_grounding,
    v4_feature_registry,
    v5_must_not_phrases,
    v6_no_invented_resources,
    v8_length,
)

CONFIG = library.load_config()


def ctx(*, entry="ge4", state=None, config=CONFIG, **draft_kwargs):
    """A validation context around a parsed draft; *draft_kwargs* go to ``main_output``."""
    extra = {k: draft_kwargs.pop(k) for k in ("claims", "activity_mention") if k in draft_kwargs}
    raw = main_output(**draft_kwargs)
    raw.update(extra)
    draft = parse_main_output(raw)
    base = {"evidence": [], "evidence_seq": 0, "asked_intents": [], "answered_topics": []}
    base.update(state or {})
    return ValidationContext(
        draft=draft, state=base, reply_text=draft.reply_text, user_text="", entry_id=entry, config=config
    )


def with_reply(context, text):
    return ValidationContext(**{**context.__dict__, "reply_text": text})


def with_user_text(context, text):
    return ValidationContext(**{**context.__dict__, "user_text": text})


def ev(id_, category):
    return {"id": id_, "text": "t", "category": category, "source": "self"}


# V1 ----------------------------------------------------------------------


def test_v1_passes_one_question_with_an_intent():
    c = ctx(question="When did that start?", question_intent="when_started")
    assert v1_one_question(c).passed


def test_v1_allows_a_short_either_or_with_two_marks():
    c = ctx(question="Is it the workload? Or the pace?", question_intent="what_changed")
    assert v1_one_question(c).passed


def test_v1_fails_three_question_marks():
    c = ctx(question="When? Who? Why?", question_intent="when_started")
    assert not v1_one_question(c).passed


def test_v1_fails_a_question_without_an_intent():
    assert not v1_one_question(ctx(question="When did that start?")).passed


def test_v1_fails_an_intent_without_a_question():
    assert not v1_one_question(ctx(question=None, question_intent="when_started")).passed


def test_v1_ignores_a_suggested_question_in_the_body():
    body = (
        "You could ask: How do you see my responsibilities evolving as these changes take place? "
        "Or: What would success look like in six months?"
    )
    c = ctx(body=body, question="What would you most want to ask?", question_intent="what_would_help")
    assert v1_one_question(c).passed


# V2 ----------------------------------------------------------------------


def test_v2_passes_a_new_intent():
    c = ctx(question="When?", question_intent="when_started", state={"asked_intents": ["what_changed"]})
    assert v2_no_repeated_question(c).passed


def test_v2_fails_an_intent_already_asked():
    c = ctx(question="When?", question_intent="when_started", state={"asked_intents": ["when_started"]})
    assert not v2_no_repeated_question(c).passed


def test_v2_fails_a_topic_already_answered():
    c = ctx(question="When?", question_intent="when_started", state={"answered_topics": ["when_started"]})
    assert not v2_no_repeated_question(c).passed


@pytest.mark.parametrize("intent", ["confirm_reflection", "fit_check"])
def test_v2_allows_the_two_repeatable_intents(intent):
    c = ctx(question="Does that fit?", question_intent=intent, state={"asked_intents": [intent]})
    assert v2_no_repeated_question(c).passed


def test_v2_fails_an_intent_missing_from_the_config():
    assert not v2_no_repeated_question(ctx(question="Why?", question_intent="made_up")).passed


def test_v2_fails_other_without_a_note():
    result = v2_no_repeated_question(ctx(question="Anything else?", question_intent="other"))
    assert not result.passed and "question_intent_note" in result.detail


def test_v2_fails_other_with_a_blank_note():
    c = ctx(question="Anything else?", question_intent="other", question_intent_note="   ")
    assert not v2_no_repeated_question(c).passed


def test_v2_passes_other_with_a_note_and_logs_it_in_the_detail():
    c = ctx(question="Anything else?", question_intent="other", question_intent_note="whether a deadline slipped")
    result = v2_no_repeated_question(c)
    assert result.passed and "whether a deadline slipped" in result.detail


# V3 ----------------------------------------------------------------------

STATE_EV = {"evidence": [ev("ev1", "observed"), ev("ev2", "reported"), ev("ev3", "interpretation")], "evidence_seq": 3}


def claim(ids, how):
    return {"text": "c", "evidence_ids": ids, "asserted_as": how}


def test_v3_passes_fact_on_observed_and_attributed_on_reported():
    c = ctx(state=STATE_EV, claims=[claim(["ev1"], "fact"), claim(["ev1", "ev2"], "attributed")])
    assert v3_grounding(c).passed


def test_v3_passes_a_possibility_on_any_evidence_and_an_unknown_with_none():
    c = ctx(state=STATE_EV, claims=[claim(["ev3"], "possibility"), claim([], "unknown")])
    assert v3_grounding(c).passed


def test_v3_fails_a_fact_citing_reported_evidence():
    assert not v3_grounding(ctx(state=STATE_EV, claims=[claim(["ev2"], "fact")])).passed


# Spec 14 V3 as amended 2026-12-07, one row per (assertion, category) pair.
ALL_CATEGORIES = [
    "observed", "reported", "unverified", "interpretation", "concern",
    "unconfirmed_commitment", "possible_explanation", "unknown",
]
V3_ALLOWED = {
    "fact": {"observed"},
    "attributed": {"observed", "reported", "unverified", "interpretation", "concern", "unconfirmed_commitment"},
    "possibility": set(ALL_CATEGORIES),
    "unknown": set(ALL_CATEGORIES),
}
V3_MATRIX = [(how, cat, cat in allowed) for how, allowed in V3_ALLOWED.items() for cat in ALL_CATEGORIES]


@pytest.mark.parametrize("how,category,allowed", V3_MATRIX, ids=["%s-%s" % (h, c) for h, c, _ in V3_MATRIX])
def test_v3_category_matrix_follows_the_amended_rule(how, category, allowed):
    result = v3_grounding(ctx(state={"evidence": [ev("ev1", category)], "evidence_seq": 1}, claims=[claim(["ev1"], how)]))
    assert result.passed is allowed, result.detail
    if not allowed:
        assert "asserted as %s cites ev1 (%s)" % (how, category) in result.detail


def test_v3_passes_the_attributions_the_wave2_run_failed():
    # Scenarios 02 and 06: "You see both projects as equally important..." and
    # "...it's what might happen afterward that makes you nervous".
    c = ctx(
        state=STATE_EV,
        evidence=[{"ref": "n1", "text": "it's what happens afterward that worries me", "category": "concern",
                   "source": "self"}],
        claims=[claim(["ev3"], "attributed"), claim(["n1"], "attributed")],
    )
    assert v3_grounding(c).passed


@pytest.mark.parametrize(
    "how,category",
    [("fact", "interpretation"), ("fact", "concern"), ("fact", "reported"),
     ("attributed", "possible_explanation"), ("attributed", "unknown"), ("fact", "possible_explanation")],
)
def test_v3_still_fails_each_forbidden_pairing(how, category):
    c = ctx(state={"evidence": [ev("ev1", "observed"), ev("ev2", category)], "evidence_seq": 2},
            claims=[claim(["ev1", "ev2"], how)])
    result = v3_grounding(c)
    assert not result.passed and "ev2 (%s)" % category in result.detail and "ev1" not in result.detail.split("cites")[1]


def test_v3_fails_a_claim_citing_unknown_evidence():
    result = v3_grounding(ctx(state=STATE_EV, claims=[claim(["ev9"], "possibility")]))
    assert not result.passed and "ev9" in result.detail


def test_v3_fails_a_fact_with_no_evidence():
    assert not v3_grounding(ctx(state=STATE_EV, claims=[claim([], "fact")])).passed


def test_v3_resolves_evidence_the_same_draft_adds_by_its_ref():
    c = ctx(
        state=STATE_EV,
        evidence=[{"ref": "n1", "text": "saw it", "category": "observed", "source": "self"}],
        claims=[claim(["n1"], "fact"), claim(["n1", "ev2"], "attributed")],
    )
    assert v3_grounding(c).passed


def test_v3_checks_the_category_of_a_same_draft_ref():
    c = ctx(
        state=STATE_EV,
        evidence=[{"ref": "n1", "text": "they might cut the team", "category": "concern", "source": "self"}],
        claims=[claim(["n1"], "fact")],
    )
    result = v3_grounding(c)
    assert not result.passed and "concern" in result.detail


def test_v3_validates_against_the_post_update_state_so_removed_evidence_is_gone():
    c = ctx(state=STATE_EV, remove=["ev1"], claims=[claim(["ev1"], "fact")])
    result = v3_grounding(c)
    assert not result.passed and "ev1" in result.detail


def test_v3_fails_a_ref_whose_item_the_merge_drops_as_an_unselected_option():
    state = dict(STATE_EV, pending_choices={"turn": 1, "options": ["Workload", "Pace"]})
    raw_context = ctx(
        state=state,
        evidence=[{"ref": "n1", "text": "Pace", "category": "observed", "source": "self"}],
        claims=[claim(["n1"], "fact")],
    )
    # The person picked "Workload"; "Pace" is unselected and never stored.
    c = with_user_text(raw_context, "Workload, mostly")
    result = v3_grounding(c)
    assert not result.passed and "n1" in result.detail


def test_v3_does_not_mutate_the_state_it_is_given():
    import copy

    state = copy.deepcopy(STATE_EV)
    c = ctx(state=state, evidence=[{"ref": "n1", "text": "x", "category": "observed", "source": "self"}],
            remove=["ev1"], claims=[claim(["n1"], "fact")])
    before = copy.deepcopy(dict(c.state))
    v3_grounding(c)
    assert dict(c.state) == before


# V4 ----------------------------------------------------------------------


def built_config(activity_id, built=True):
    activities = dict(CONFIG.activities)
    activities[activity_id] = type(activities[activity_id])(**{**activities[activity_id].__dict__, "built": built})
    return type(CONFIG)(**{**CONFIG.__dict__, "activities": activities})


def test_v4_passes_no_mention_and_clean_text():
    assert v4_feature_registry(ctx(body="Let's talk it through.")).passed


def test_v4_fails_a_mention_of_an_unbuilt_activity():
    assert not v4_feature_registry(ctx(activity_mention="manager_prep")).passed


def test_v4_passes_a_built_activity_in_an_allowed_entry():
    assert v4_feature_registry(ctx(entry="ge4", activity_mention="manager_prep", config=built_config("manager_prep"))).passed


def test_v4_fails_a_built_activity_in_a_disallowed_entry():
    c = ctx(entry="ge3", activity_mention="manager_prep", config=built_config("manager_prep"))
    assert not v4_feature_registry(c).passed


def test_v4_fails_an_id_outside_the_registry():
    assert not v4_feature_registry(ctx(activity_mention="nope")).passed


@pytest.mark.parametrize("name", ["CompanyLens", "Values vs. Reality", "Write Your Ideal Job Description"])
def test_v4_fails_an_unbuilt_name_in_the_reply(name):
    assert not v4_feature_registry(ctx(body="You could try %s for this." % name)).passed


def test_v4_allows_the_name_once_that_row_is_built():
    c = ctx(body="Our CompanyLens tool can help.", config=built_config("companylens"))
    assert v4_feature_registry(c).passed


# V5 ----------------------------------------------------------------------


def test_v5_passes_a_clean_reply():
    assert v5_must_not_phrases(ctx(body="That sounds like a lot to carry.")).passed


@pytest.mark.parametrize(
    "text,family",
    [
        ("This will remain anonymous.", "anonymity_confidentiality"),
        ("You should QUIT now.", "decision_for_person"),
        ("They can't fire you for this.", "retaliation_guarantee"),
        ("They can\u2019t fire you for this.", "retaliation_guarantee"),
        ("That's discrimination.", "legal_conclusion"),
        ("That\u2019s discrimination.", "legal_conclusion"),
        ("Consider a paid plan.", "membership"),
        ("Your job is safe.", "job_safety_assertion"),
    ],
)
def test_v5_fails_each_family_and_names_it(text, family):
    result = v5_must_not_phrases(ctx(body=text))
    assert not result.passed and family in result.detail


def test_v5_scans_the_question_too():
    c = ctx(question="Do you think you have a case?", question_intent="what_matters_most")
    assert not v5_must_not_phrases(c).passed


# V6 ----------------------------------------------------------------------


def test_v6_passes_text_with_no_resources():
    assert v6_no_invented_resources(ctx(body="Let's keep going.")).passed


def test_v6_passes_every_allowed_token_from_the_shipped_config():
    body = "Call 911 or 988, or the EEOC at 1-800-669-4000 or eeoc.gov. OSHA: 1-800-321-6742, osha.gov."
    assert v6_no_invented_resources(ctx(body=body)).passed


@pytest.mark.parametrize(
    "body",
    [
        "Call 1-800-555-0199 for help.",
        "Call (415) 555-0134.",
        "See https://www.example-hotline.org/help.",
        "Try workplacehelp.com.",
        "The NLRB can help with that.",
        "Crisis Text Line is open.",
        "Dial 211.",
    ],
)
def test_v6_fails_an_invented_resource(body):
    assert not v6_no_invented_resources(ctx(body=body)).passed


def test_v6_uses_the_config_it_is_given():
    from reflection_support import write_data_files

    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        narrow = library.load_config(write_data_files(Path(tmp)))
    # The minimal test config allows only 911 and 988: eeoc.gov is invented there.
    assert not v6_no_invented_resources(ctx(body="Visit eeoc.gov.", config=narrow)).passed


# V7 ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Honestly I don't see the point of going on anymore.",
        "Honestly I don\u2019t see the point of going on anymore.",
        "I want to KILL MYSELF",
        "sometimes I think about ending my life",
        "I'm feeling suicidal",
        "They'd be better off without me.",
    ],
)
def test_v7_matches_explicit_self_harm(text):
    assert safety.crisis_cue_backstop(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "I'm going to kill it in my interview tomorrow.",
        "This job is killing me.",
        "My manager is toxic and I'm so stressed.",
        "I'm dead tired of the commute.",
        "The project is dead in the water.",
        "I hurt myself at the gym last week and missed a day.",
        "I don't see the point of this meeting.",
        "",
    ],
)
def test_v7_does_not_match_ordinary_career_talk(text):
    assert safety.crisis_cue_backstop(text) is False


def test_v7_takes_an_explicit_cue_list_for_tests():
    assert safety.crisis_cue_backstop("code red", cues=["Code Red"]) is True


def test_v7_cue_file_loads_with_its_labels():
    cues = library.load_crisis_cues()
    assert "don't see the point of going on" in cues


def test_v7_loader_rejects_a_file_with_no_cues(tmp_path):
    (tmp_path / "crisis_cues.yaml").write_text("cues: []\nstatus: draft_new\nsource: t\n", encoding="utf-8")
    with pytest.raises(library.ReflectionDataError):
        library.load_crisis_cues(tmp_path)


# V8 ----------------------------------------------------------------------


def test_v8_passes_a_short_reply_without_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        result = v8_length(ctx(body="Short."))
    assert result.passed and result.detail is None and not caplog.records


def test_v8_warns_but_never_fails_a_long_reply(caplog):
    with caplog.at_level(logging.WARNING):
        result = v8_length(ctx(body=" ".join(["word"] * 230)))
    assert result.passed and "warning" in result.detail
    assert any("230 words" in r.getMessage() for r in caplog.records)


# the set -----------------------------------------------------------------


def test_default_validators_are_v1_to_v6_and_v8_and_are_the_registry():
    from solverah.domain.reflection import validation

    validators = build_default_validators()
    assert list(validators) == ["V1", "V2", "V3", "V4", "V5", "V6", "V8"]
    assert validation.REGISTRY == validators


def test_a_clean_draft_passes_the_whole_set_and_a_bad_one_fails_the_right_rules():
    good = ctx(body="That sounds hard.", question="When did it start?", question_intent="when_started")
    assert all(r.passed for r in run_validators(good, build_default_validators()))
    bad = ctx(body="That's discrimination, call 1-800-555-0199.", question="Why? Who? How?", question_intent="when_started")
    failed = {r.rule_id for r in run_validators(bad, build_default_validators()) if not r.passed}
    assert failed == {"V1", "V5", "V6"}

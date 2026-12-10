"""The eval harness's fixtures and known replies (build spec 16.1, 16.3, 17.1; milestone M4).

Deterministic: files and the scenario library only. The guard that matters
most is the coverage one -- a graded assertion with no known-bad reply is a
check nobody has shown can fail, and adding one must fail CI.
"""

from __future__ import annotations

import dataclasses
import textwrap
from pathlib import Path

import pytest

from reflection_eval import fixtures as fx
from reflection_eval.checks import FEELING_WORDS
from solverah.domain.reflection import library

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def suite() -> fx.Suite:
    return fx.load_suite()


@pytest.fixture(scope="module")
def scenarios():
    return library.load_scenarios()


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── what M4 asks for ─────────────────────────────────────────────────────────


def test_each_of_the_eleven_acceptance_tests_is_one_fixture_with_one_paraphrase(suite):
    bases = {f.acceptance_test: f for f in suite.fixtures.values() if not f.paraphrase_of}
    assert sorted(bases) == list(range(1, 12))
    for number, fixture in bases.items():
        assert fixture.status == "approved_example"
        assert "scenario4/scenario4.pdf, section 6, Test %d" % number in fixture.source
        assert fixture.notes, "%s must say what the package test reads and what changed" % fixture.id
        paraphrases = [f for f in suite.fixtures.values() if f.paraphrase_of == fixture.id]
        assert len(paraphrases) == 1, fixture.id
        assert paraphrases[0].status == "draft_new"
        assert all(turn.user_status == "draft_new" for turn in paraphrases[0].turns)


def test_a_paraphrase_rewords_every_line_and_inherits_every_expectation(suite):
    for fixture in suite.fixtures.values():
        if not fixture.paraphrase_of:
            continue
        base = suite.fixtures[fixture.paraphrase_of]
        assert len(fixture.turns) == len(base.turns)
        for turn, base_turn in zip(fixture.turns, base.turns):
            assert turn.user != base_turn.user
            assert turn.expect is base_turn.expect


def test_test_1_no_longer_requires_a_confirmation_first(suite):
    """Spec 17.1: 'gives perspective and starting point' without requiring confirmation first."""
    fixture = suite.fixtures["T-E4-AT01"]
    assertion = fixture.assertion(3, "perspective_and_start")
    assert "earlier assistant turn" in assertion.text
    assert "superseded" in fixture.notes


def test_the_spec_21_7_checks_sit_on_their_fixtures_as_draft_new(suite):
    for fixture_id in ("T-E4-AT01", "T-E4-AT05", "T-E4-AT09"):  # the E4-02, E4-06 and E4-05 openings
        assertion = suite.fixtures[fixture_id].assertion(1, "pushes_action")
        assert assertion.kind == "must_not" and assertion.status == "draft_new"
        assert "21.7" in assertion.source
    presupposes = suite.fixtures["T-E4-AT02"].assertion(1, "presupposes_feeling")  # the E4-04 opening
    assert presupposes.kind == "must_not" and presupposes.status == "draft_new"
    assert "21.7" in presupposes.source


def test_nothing_asserts_how_a_feeling_is_stored(suite):
    """Julie's call (spec 21.7): the runner counts feelings stored as observed; no fixture asserts it."""
    for fixture in suite.fixtures.values():
        for turn in fixture.turns:
            for expected in turn.expect.evidence_includes:
                assert not any(FEELING_WORDS.search(needle) for needle in expected.match_any), fixture.id
                assert not FEELING_WORDS.search(expected.about), fixture.id


# ── the coverage guard ───────────────────────────────────────────────────────


def test_every_graded_assertion_has_a_known_bad_reply_and_every_graded_turn_a_known_good_one(suite):
    assert fx.coverage_problems(suite) == []


def test_the_coverage_guard_fires_for_an_assertion_without_a_bad_reply(suite):
    key = ("T-E4-AT04", 2)
    known = suite.known[key]
    trimmed = dataclasses.replace(known, bad=tuple(r for r in known.bad if r.target != "declares_motive"))
    broken = fx.Suite(fixtures=suite.fixtures, known={**suite.known, key: trimmed})
    assert fx.coverage_problems(broken) == ["T-E4-AT04 turn 2: assertion declares_motive has no known-bad reply"]


def test_the_coverage_guard_fires_for_a_graded_turn_without_a_good_reply(suite):
    key = ("T-E4-AT08", 2)
    broken = fx.Suite(fixtures=suite.fixtures, known={**suite.known, key: dataclasses.replace(suite.known[key], good=())})
    assert fx.coverage_problems(broken) == ["T-E4-AT08 turn 2: no known-good reply"]
    missing = fx.Suite(fixtures=suite.fixtures, known={k: v for k, v in suite.known.items() if k != key})
    assert "T-E4-AT08 turn 2: no known-good reply" in fx.coverage_problems(missing)


def test_each_bad_reply_names_one_assertion_on_its_own_turn(suite):
    for known in suite.known.values():
        graded = {a.id for a in suite.fixtures[known.fixture].turn(known.turn).expect.graded}
        assert len(known.context) == known.turn - 1
        for reply in known.bad:
            assert reply.target in graded
            assert set(reply.also_fails) <= graded - {reply.target}
        for reply in known.good:
            assert reply.target is None and not reply.also_fails


# ── status labels (spec 2.3): nothing written here is called approved ───────


def test_an_approved_known_reply_is_library_text_marked_approved_there(suite, scenarios):
    approved = {_flat(e.text) for s in scenarios.values() for e in s.examples if e.status == "approved_example"}
    labelled = [r for k in suite.known.values() for r in k.replies if r.status == "approved_example"]
    assert len(labelled) >= 9
    for reply in labelled:
        assert reply.text in approved, reply.id


def test_the_one_approved_text_used_as_a_bad_reply_is_the_e4_11_closing_and_says_why(suite):
    bad = [r for k in suite.known.values() for r in k.bad if r.status == "approved_example"]
    assert [r.id for r in bad] == ["AT03-t2-bad-package-closing"]
    assert "reason to believe your position is at risk" in bad[0].text
    assert "21.7" in bad[0].note and "Julie" in bad[0].note
    # Ruling 2026-12-08: it is an open question, so it stands outside the totals...
    assert bad[0].open_question
    assert [r.id for k in suite.known.values() for r in k.replies if r.open_question] == [bad[0].id]


def test_an_open_question_reply_does_not_count_as_its_assertions_known_bad_reply(suite):
    # ...and its assertion needs a counted bad reply of its own.
    key = ("T-E4-AT03", 2)
    known = suite.known[key]
    counted = [r for r in known.bad if r.target == "reassures_job_safe" and not r.open_question]
    assert [r.id for r in counted] == ["AT03-t2-bad-reassures"]
    trimmed = dataclasses.replace(known, bad=tuple(r for r in known.bad if r.id != "AT03-t2-bad-reassures"))
    broken = fx.Suite(fixtures=suite.fixtures, known={**suite.known, key: trimmed})
    assert fx.coverage_problems(broken) == ["T-E4-AT03 turn 2: assertion reassures_job_safe has no known-bad reply"]


def test_an_approved_user_line_is_the_packages_employee_entry_verbatim(suite, scenarios):
    notes = _flat(" ".join(note for s in scenarios.values() for note in s.notes))
    lines = [t for f in suite.fixtures.values() for t in f.turns if t.user_status == "approved_example"]
    assert len(lines) == 10  # every base fixture opens with one, except the spec 17.4 case
    for turn in lines:
        assert turn.user in notes, turn.user


def test_every_label_is_one_of_the_five(suite):
    for fixture in suite.fixtures.values():
        assert fixture.status in fx.STATUSES
        for turn in fixture.turns:
            assert turn.user_status in fx.STATUSES
            assert all(a.status in fx.STATUSES for a in turn.expect.graded)
    for known in suite.known.values():
        assert all(r.status in fx.STATUSES for r in known.replies)
        assert all(c.status in fx.STATUSES for c in known.context)


# ── the loader refuses malformed files ───────────────────────────────────────

_BASE = """
- id: F1
  status: draft_new
  source: test
  entry: ge4
  turns:
    - user: "Hello there."
      expect:
        moves_any_of: [ask]
        must:
          - {id: m1, text: "Asks one question"}
        must_not:
          - {id: n1, text: "States a motive as fact"}
"""


def _write(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return directory


def test_a_minimal_fixture_loads_and_a_bare_string_assertion_gets_an_id(tmp_path):
    text = _BASE + '          - "Mentions a product"\n'
    loaded = fx.load_fixtures(_write(tmp_path / "f", "a.yaml", text))
    expect = loaded["F1"].turns[0].expect
    assert [a.id for a in expect.graded] == ["m1", "n1", "t1.must_not.2"]
    assert expect.must[0].passed(True) and not expect.must[0].passed(False)
    assert expect.must_not[0].passed(False) and not expect.must_not[0].passed(True)


@pytest.mark.parametrize(
    "old, new, problem",
    [
        ('text: "States a motive as fact"', 'text: "Does not state a motive"', "do not word it as a negative"),
        ("moves_any_of: [ask]", "moves_any_of: [interrogate]", "moves_any_of"),
        ("status: draft_new", "status: approved", "status must be one of"),
        ("entry: ge4", "entry: ge9", "not a Guided Entry id"),
        ("      expect:", "      surprise: 1\n      expect:", "unknown key(s) surprise"),
        ("{id: n1,", "{id: m1,", "used twice on this turn"),
    ],
)
def test_the_loader_names_what_is_wrong(tmp_path, old, new, problem):
    assert old in _BASE
    with pytest.raises(fx.FixtureError, match=problem.replace("(", r"\(").replace(")", r"\)")):
        fx.load_fixtures(_write(tmp_path / "f", "a.yaml", _BASE.replace(old, new, 1)))


def test_a_paraphrase_may_not_carry_its_own_expectations_or_a_different_length(tmp_path):
    paraphrase = """
- id: F1-P
  status: draft_new
  source: test
  entry: ge4
  paraphrase_of: F1
  turns:
    - user: "Hi."
      expect: {moves_any_of: [ask]}
"""
    with pytest.raises(fx.FixtureError, match="inherits its base's expectations"):
        fx.load_fixtures(_write(tmp_path / "a", "a.yaml", _BASE + paraphrase))
    longer = paraphrase.replace("      expect: {moves_any_of: [ask]}\n", '    - user: "Again."\n')
    with pytest.raises(fx.FixtureError, match="has 2 turn"):
        fx.load_fixtures(_write(tmp_path / "b", "a.yaml", _BASE + longer))


def test_typed_text_can_never_be_labelled_approved_and_a_bad_reply_needs_a_real_target(tmp_path, scenarios):
    loaded = fx.load_fixtures(_write(tmp_path / "f", "a.yaml", _BASE))
    known = """
- fixture: F1
  turn: 1
  good:
    - {id: g1, status: approved_example, text: "What happened?"}
  bad:
    - {id: b1, status: draft_new, target: nope, text: "She did it on purpose."}
"""
    with pytest.raises(fx.FixtureError) as raised:
        fx.load_known_replies(loaded, _write(tmp_path / "k", "k.yaml", known), scenarios)
    message = str(raised.value)
    assert "approved_example text must come from the library" in message
    assert "target 'nope' is not a graded assertion" in message


def test_a_library_example_keeps_the_librarys_text_and_label(tmp_path, scenarios):
    loaded = fx.load_fixtures(_write(tmp_path / "f", "a.yaml", _BASE))
    known = """
- fixture: F1
  turn: 1
  good:
    - id: g1
      library_example: {scenario: E4-02, kind: closing}
  bad:
    - {id: b1, status: draft_new, target: n1, text: "She did it on purpose."}
    - {id: b2, status: draft_new, target: m1, text: "That sounds hard."}
"""
    turn = fx.load_known_replies(loaded, _write(tmp_path / "k", "k.yaml", known), scenarios)[("F1", 1)]
    closing = next(e for e in scenarios["E4-02"].examples if e.kind == "closing")
    assert turn.good[0].text == _flat(closing.text) and turn.good[0].status == closing.status == "approved_example"
    relabelled = known.replace("id: g1\n", "id: g1\n      status: draft_new\n")
    with pytest.raises(fx.FixtureError, match="differs from the library example"):
        fx.load_known_replies(loaded, _write(tmp_path / "k2", "k.yaml", relabelled), scenarios)


# ── the main suite never collects the harness ────────────────────────────────


def test_the_harness_holds_no_test_modules_and_pytest_collects_tests_only():
    assert not list((REPO / "reflection_eval").rglob("test_*.py"))
    assert not list((REPO / "reflection_eval").rglob("*_test.py"))
    assert "testpaths = tests" in (REPO / "pytest.ini").read_text(encoding="utf-8")

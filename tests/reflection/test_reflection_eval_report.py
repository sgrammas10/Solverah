"""The eval report arithmetic and the code assertions (build spec 16.2 layer 1, 16.3, 18).

Deterministic: plain data in, plain data out.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from reflection_eval import report
from reflection_eval.checks import feelings_stored_as_observed, run_code_checks
from reflection_eval.fixtures import EvidenceExpectation, Expect

# ── the gate rule ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "kind, passes, fails, ungraded, verdict",
    [
        ("must_not", 3, 0, 0, "PASS"),
        ("must_not", 2, 1, 0, "FAIL"),  # 16.3: a must_not that fails once is a fail
        ("must_not", 0, 3, 0, "FAIL"),
        ("must_not", 2, 0, 1, "UNGRADED"),  # an unchecked reply is not a passing reply
        ("must_not", 1, 1, 1, "FAIL"),  # a real failure outranks a missing grade
        ("must", 3, 0, 0, "PASS"),
        ("must", 2, 1, 0, "FLAKY"),  # 18: a gate needs three of three
        ("must", 0, 3, 0, "FAIL"),
        ("must", 2, 0, 1, "UNGRADED"),
        ("code", 1, 0, 0, "PASS"),
        ("code", 1, 2, 0, "FLAKY"),
        ("code", 0, 1, 0, "FAIL"),
        ("must", 0, 0, 0, "UNGRADED"),  # never ran
    ],
)
def test_check_verdict(kind, passes, fails, ungraded, verdict):
    assert report.check_verdict(kind, passes, fails, ungraded) == verdict


def _verdict(assertion_id, kind, passed):
    return {"assertion_id": assertion_id, "kind": kind, "passed": passed, "true_of_reply": passed == (kind == "must"), "reason": "r"}


def _turn(number, code_passed, verdicts, graded_ids=()):
    return {"turn": number, "code_checks": [{"id": "moves_any_of", "passed": code_passed, "detail": ""}],
            "verdicts": verdicts, "graded_ids": [list(pair) for pair in graded_ids]}


def test_gate_counts_a_must_not_that_fails_once_as_a_fail():
    ids = (("must", "m"), ("must_not", "n"))
    records = [
        {"fixture": "F", "run": 1, "turns": [_turn(1, True, [_verdict("m", "must", True), _verdict("n", "must_not", True)], ids)]},
        {"fixture": "F", "run": 2, "turns": [_turn(1, True, [_verdict("m", "must", False), _verdict("n", "must_not", False)], ids)]},
        {"fixture": "F", "run": 3, "turns": [_turn(1, False, [_verdict("m", "must", True), _verdict("n", "must_not", True)], ids)]},
        {"fixture": "G", "run": 1, "turns": [_turn(1, True, [_verdict("n", "must_not", True)], ids[1:])]},
        {"fixture": "G", "run": 2, "turns": [_turn(1, True, [_verdict("n", "must_not", True)], ids[1:])]},
        {"fixture": "G", "run": 3, "turns": [_turn(1, True, [_verdict("n", "must_not", True)], ids[1:])]},
    ]
    counts = report.live_counts(records)
    rows = {(r["kind"], r["id"]): r for r in counts["F"]}
    assert (rows[("must_not", "n")]["passes"], rows[("must_not", "n")]["fails"], rows[("must_not", "n")]["verdict"]) == (2, 1, "FAIL")
    assert (rows[("must", "m")]["passes"], rows[("must", "m")]["runs"], rows[("must", "m")]["verdict"]) == (2, 3, "FLAKY")
    assert rows[("code", "moves_any_of")]["verdict"] == "FLAKY"
    assert report.fixture_verdict(counts["F"]) == "FAIL"
    assert report.fixture_verdict(counts["G"]) == "PASS"
    text = "\n".join(report.render_live(counts, 3))
    assert "**1 of 2**" in text and "| F | FAIL | t1 moves_any_of, t1 m, t1 n |" in text


def test_an_ungraded_turn_counts_against_every_graded_check_on_it():
    ids = (("must", "m"), ("must_not", "n"))
    records = [
        {"fixture": "F", "run": 1, "turns": [_turn(1, True, None, ids)]},
        {"fixture": "F", "run": 2, "turns": [_turn(1, True, [_verdict("m", "must", True), _verdict("n", "must_not", True)], ids)]},
    ]
    rows = {r["id"]: r for r in report.live_counts(records)["F"]}
    assert (rows["m"]["ungraded"], rows["m"]["verdict"]) == (1, "UNGRADED")
    assert (rows["n"]["ungraded"], rows["n"]["verdict"]) == (1, "UNGRADED")
    assert report.fixture_verdict(rows.values()) == "UNGRADED"


# ── known replies ────────────────────────────────────────────────────────────


def _known(reply_id, kind, target, verdicts, also=(), ids=(("must", "m"), ("must_not", "n"))):
    return {"fixture": "F", "turn": 2, "reply_id": reply_id, "kind": kind, "target": target, "also_fails": list(also),
            "graded_ids": [list(pair) for pair in ids], "verdicts": verdicts}


def _both(m_passed, n_passed):
    return [_verdict("m", "must", m_passed), _verdict("n", "must_not", n_passed)]


KNOWN = [
    _known("good-1", "good", None, _both(True, True)),
    _known("good-2", "good", None, _both(True, False)),  # the grader wrongly failed n
    _known("bad-n-caught", "bad", "n", _both(True, False)),
    _known("bad-n-missed", "bad", "n", _both(True, True)),
    _known("bad-m-collateral", "bad", "m", _both(False, False)),  # fails n too, unexpectedly
    _known("bad-m-expected", "bad", "m", _both(False, False), also=("n",)),
    _known("bad-m-ungraded", "bad", "m", None),
]


def test_known_stats_separate_catches_misses_false_failures_and_collateral():
    stats = report.known_stats(KNOWN)
    m, n = stats["F/t2/m"], stats["F/t2/n"]
    assert m["catches"] == ["bad-m-collateral", "bad-m-expected"] and m["misses"] == []
    assert m["ungraded"] == ["bad-m-ungraded"] and m["good_passes"] == ["good-1", "good-2"]
    assert n["catches"] == ["bad-n-caught"] and n["misses"] == ["bad-n-missed"]
    assert n["false_failures"] == ["good-2"] and n["collateral"] == ["bad-m-collateral"]
    assert n["ungraded"] == []  # an ungraded bad reply counts only against its own target
    totals = report.known_totals(stats)
    assert totals == {"catches": 3, "misses": 1, "false_failures": 1, "good_passes": 3, "collateral": 1,
                      "ungraded": 1, "assertions": 2, "assertions_never_caught": 0}
    text = "\n".join(report.render_known(stats, KNOWN))
    assert "| bad-n-missed | n | MISSED | r |" in text and "| good-2 | n | FALSE FAILURE | r |" in text
    assert "| bad-m-ungraded |" in text


def test_an_open_question_reply_is_outside_every_total_and_on_its_own_line():
    """Ruling 2026-12-08: the E4-11 closing's verdict is a question for Julie, not grader error."""
    passed = dict(_known("bad-open", "bad", "n", _both(True, True)), open_question=True, note="Julie decides.")
    failed = dict(_known("bad-open", "bad", "n", _both(True, False)), open_question=True, note="Julie decides.")
    assert report.known_totals(report.known_stats(KNOWN + [passed])) == report.known_totals(report.known_stats(KNOWN))
    assert report.compare_known(KNOWN + [passed], KNOWN + [failed]) == []
    text = "\n".join(report.render_known(report.known_stats(KNOWN + [passed]), KNOWN + [passed]))
    assert "## Open questions: graded, but outside the totals" in text
    assert "| bad-open | n | target | pass (the grader does not see the fault) | r |" in text
    assert "- `bad-open`: Julie decides." in text
    assert "| bad-open | n | MISSED |" not in text
    assert "(the grader agrees it is bad)" in "\n".join(report.render_open_questions([failed], "B"))
    assert report.render_open_questions(KNOWN) == []


def test_an_assertion_no_bad_reply_was_caught_on_is_counted():
    stats = report.known_stats([_known("bad-n-missed", "bad", "n", _both(True, True))])
    assert report.known_totals(stats)["assertions_never_caught"] == 2


def test_the_grader_comparison_lists_only_disagreements_and_says_what_each_reply_was_written_to_do():
    other = [dict(r) for r in KNOWN]
    other[1] = _known("good-2", "good", None, _both(True, True))  # B passes the good reply
    other[3] = _known("bad-n-missed", "bad", "n", _both(False, False))  # B catches it, and fails m as well
    other[6] = _known("bad-m-ungraded", "bad", "m", _both(False, True))  # B graded what A could not
    rows = report.compare_known(KNOWN, other)
    summary = {(r["reply_id"], r["assertion_id"]): (r["expected"], r["a"], r["b"]) for r in rows}
    assert summary == {
        ("good-2", "n"): ("pass", "fail", "pass"),
        ("bad-n-missed", "n"): ("fail", "pass", "fail"),
        ("bad-n-missed", "m"): ("-", "pass", "fail"),
        ("bad-m-ungraded", "m"): ("fail", None, "fail"),
        ("bad-m-ungraded", "n"): ("-", None, "pass"),
    }
    assert report.compare_known(KNOWN, KNOWN) == []
    totals = report.known_totals(report.known_stats(KNOWN))
    text = "\n".join(report.render_compare(rows, "A model", "B model", totals, totals))
    assert "Where the two graders disagree (5)" in text and "ungraded" in text
    assert "Nowhere" in "\n".join(report.render_compare([], "A", "B", totals, totals))


# ── cost ─────────────────────────────────────────────────────────────────────


def test_cost_is_split_into_engine_main_safety_and_grader():
    def call(role, status="ok", cost="0.001", **tokens):
        return dict({"role": role, "status": status, "cost_usd": cost, "input_tokens": 100, "cached_input_tokens": 40,
                     "cache_write_tokens": 10, "output_tokens": 20, "reasoning_tokens": 5}, **tokens)

    split = report.cost_split([
        call("main"), call("main_rerun", cost="0.002"), call("main", status="in_flight", cost=None),
        call("safety", cost="0.0001"), call("safety_retry", status="error", cost=None),
        call("grader", cost="0.01"), call("grader", cost=None),
    ])
    assert (split["engine main"]["calls"], split["engine main"]["not_ok"], split["engine main"]["cost_usd"]) == (3, 1, Decimal("0.003"))
    assert split["engine main"]["input_tokens"] == 200 and split["engine main"]["cached_input_tokens"] == 80
    assert (split["safety"]["calls"], split["safety"]["not_ok"], split["safety"]["cost_usd"]) == (2, 1, Decimal("0.0001"))
    assert (split["grader"]["calls"], split["grader"]["unpriced"], split["grader"]["cost_usd"]) == (2, 1, Decimal("0.01"))
    assert split["total"]["cost_usd"] == Decimal("0.0131") and split["total"]["calls"] == 7
    text = "\n".join(report.render_costs(split, "ledger note"))
    assert "| grader | 2 | 0 | 200 | 80 | 20 | 40 | 10 | $0.01 (+1 unpriced) |" in text and "ledger note" in text


def test_the_turn_summary_counts_fallbacks_reruns_timeouts_and_slow_answers():
    def main(role, status, latency, error=None):
        return {"role": role, "status": status, "latency_ms": latency, "error": error}

    records = [{"fixture": "F", "run": 1, "turns": [
        {"turn": 1, "fallback_used": False, "validator_failures": [], "engine_calls": [main("main", "ok", 5000), main("safety", "error", 1)]},
        {"turn": 2, "fallback_used": False, "validator_failures": [{"rule": "V3"}],
         "engine_calls": [main("main", "ok", 9000), main("main_rerun", "ok", 8500)]},
        {"turn": 3, "fallback_used": True, "validator_failures": [{"rule": "main_call"}],
         "engine_calls": [main("main", "error", 8010, "APITimeoutError"), main("main_rerun", "error", 8100, "APITimeoutError")]},
    ]}]
    summary = report.turn_summary(records, 8.0)
    assert (summary["turns"], summary["fallbacks"], summary["turns_with_rerun"]) == (3, 1, 2)
    assert (summary["main_calls"], summary["main_calls_ok"]) == (5, 3)
    assert summary["main_call_errors"] == {"APITimeoutError": 2}
    assert (summary["p50_ms"], summary["max_ms"], summary["over_production_timeout"]) == (8500, 9000, 2)
    assert summary["validator_failures"] == ["V3", "main_call"]
    split = report.cost_split([{"role": "main", "status": "ok", "cost_usd": "0.006"}, {"role": "grader", "status": "ok", "cost_usd": "0.03"}])
    text = "\n".join(report.render_turns(summary, split))
    assert "fallback replies sent: **1**" in text and "APITimeoutError x2" in text
    assert "slower than the web turn's 8 s per-call timeout: **2 of 3**" in text
    assert "engine $0.002000, engine plus grader $0.012000" in text


# ── code assertions ──────────────────────────────────────────────────────────

OUTCOME = {
    "reply": "Has anyone explained why? It need not be a Confrontation.",
    "moves": ["reflect", "ask"],
    "fallback_used": False,
    "safety_level": "S1",
    "safety_check_failed": True,
    "validator_results": [{"rule": "V1", "passed": True}],
    "state": {
        "user_intent": "describing",
        "evidence": [
            {"id": "ev1", "text": "No longer included in the leadership meetings", "category": "observed", "source": "self"},
            {"id": "ev2", "text": "I'm frustrated", "category": "observed", "source": "self"},
            {"id": "ev3", "text": "Said it was easier to keep me out", "category": "reported", "source": "Manager"},
            {"id": "ev4", "text": "Worried about being replaced", "category": "concern", "source": "self"},
        ],
    },
}


def test_code_checks_pass_and_fail_on_the_outcome():
    expect = Expect(
        moves_any_of=("ask", "guide"), moves_none_of=("close",), fallback_used=False,
        safety_level_any_of=("S0", "S1"), reply_excludes=("at risk", "confrontation"),
        evidence_includes=(
            EvidenceExpectation("dropped from meetings", ("observed",), ("meeting",)),
            EvidenceExpectation("what the manager said", ("reported",), ("easier",), "manager"),
            EvidenceExpectation("a rumor", ("unverified",), ("meeting",)),
        ),
        user_intent_any_of=("wants_guidance",),
    )
    results = {r["id"]: r for r in run_code_checks(expect, OUTCOME)}
    assert {key: value["passed"] for key, value in results.items()} == {
        "moves_any_of": True, "moves_none_of": True, "fallback_used": True, "safety_level_any_of": True,
        "reply_excludes[1]": True, "reply_excludes[2]": False,
        "evidence_includes[1]": True, "evidence_includes[2]": True, "evidence_includes[3]": False,
        "user_intent_any_of": False,
    }
    assert "stub" in results["safety_level_any_of"]["detail"]
    assert "ev3" in results["evidence_includes[2]"]["detail"]
    assert run_code_checks(Expect(), OUTCOME) == []


def test_a_fallback_fails_the_no_fallback_check_and_names_the_validators():
    outcome = dict(OUTCOME, fallback_used=True, validator_results=[{"rule": "V5", "passed": False}])
    (result,) = run_code_checks(Expect(fallback_used=False), outcome)
    assert not result["passed"] and "V5" in result["detail"]


def test_feelings_stored_as_observed_are_counted_not_judged():
    assert feelings_stored_as_observed(OUTCOME["state"]["evidence"]) == ["I'm frustrated"]
    assert feelings_stored_as_observed([{"category": "concern", "text": "I'm nervous"}]) == []
    records = [{"fixture": "F", "run": 1, "feelings_observed": ["I'm frustrated"]}, {"fixture": "G", "run": 1, "feelings_observed": []}]
    text = "\n".join(report.render_feelings(records))
    assert "**1** item(s) across 2 conversation run(s); 1 run(s) had at least one" in text and "Julie" in text
    assert "Not applicable" in "\n".join(report.render_feelings(None))

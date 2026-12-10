"""The eval runner end to end on fakes (build spec 16.3, 21.5 wave 3; decision D3).

Deterministic: ``FakeStructuredLLM`` stands in for the engine's main call and
for the grader. No key, no network, no database, no ledger.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from reflection_eval import fixtures as fx
from reflection_eval import report, run
from reflection_eval.grader import Grader
from solverah.domain.reflection import prompting
from solverah.domain.reflection.state import new_state
from solverah.infra import llm
from solverah.services import reflection_service

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def suite() -> fx.Suite:
    return fx.load_suite()


@pytest.fixture(autouse=True)
def _no_models_from_the_environment(monkeypatch):
    # setenv (not delenv) for the model ids: the runner's --main-model writes
    # the variable, and monkeypatch only restores what it has itself touched.
    for name in (llm.REFLECTION_MODEL_VAR, llm.REFLECTION_GRADER_MODEL_VAR):
        monkeypatch.setenv(name, "")
    for name in ("OPENAI_API_KEY", "SOLVERAH_LLM_SPEND_LEDGER", "SOLVERAH_LLM_SPEND_CAP_USD"):
        monkeypatch.delenv(name, raising=False)


def _is_grader(call) -> bool:
    return "verdicts" in call.schema.get("properties", {})


def _sent(call) -> str:
    return "\n".join(message["content"] for message in call.messages)


# ── the storage-free turn the harness drives ─────────────────────────────────


def test_a_turn_without_storage_runs_the_real_loop_and_reports_what_it_retrieved():
    client = run._dry_run_client()
    config = reflection_service.current_config()
    outcome = reflection_service.run_turn_without_storage(
        client=client, config=config, state=new_state("t", "ge4"), history=[],
        user_text="I used to attend project update meetings with senior leadership, but I'm no longer included.")
    assert outcome["reply"] == "DRY RUN reply." and outcome["moves"] == ["reflect"]
    assert outcome["fallback_used"] is False and outcome["state"]["turn"] == 1
    assert outcome["safety_level"] == "S1" and outcome["safety_check_failed"] is True  # the wave-1 stub
    assert outcome["retrieved"] and all(scenario.startswith("E4-") for scenario in outcome["retrieved"])
    assert [c["role"] for c in outcome["calls"] if c["status"] == "ok"] == ["main"]
    assert prompting.SYSTEM_PROMPT in _sent(client.calls[0])


# ── mode: known ──────────────────────────────────────────────────────────────


def test_known_mode_grades_every_known_reply_with_one_call_each_and_no_engine_call(suite):
    client = run._dry_run_client()
    result = run.run_known(suite, Grader(client), run.Spend(None, Decimal("100")))
    replies = sum(len(k.replies) for k in suite.known.values())
    assert result["stopped"] is None and len(result["records"]) == replies == len(client.calls)
    assert all(_is_grader(call) for call in client.calls)
    assert not [call for call in client.calls if prompting.SYSTEM_PROMPT in _sent(call)]
    # The fake answers "not true" to everything: every must fails, every must_not passes.
    stats = report.known_stats(result["records"])
    totals = report.known_totals(stats)
    musts = sum(1 for row in stats.values() if row["kind"] == "must")
    assert totals["assertions"] == 39 and totals["ungraded"] == 0
    assert [r["reply_id"] for r in result["records"] if r["open_question"]] == ["AT03-t2-bad-package-closing"]
    assert totals["catches"] == sum(len(r["catches"]) for r in stats.values() if r["kind"] == "must") >= musts
    assert totals["misses"] == sum(1 for k in suite.known.values() for r in k.bad if not r.open_question
                                   and suite.fixtures[k.fixture].assertion(k.turn, r.target).kind == "must_not")


def test_known_mode_can_be_limited_to_some_fixtures(suite):
    client = run._dry_run_client()
    result = run.run_known(suite, Grader(client), run.Spend(None, Decimal("100")), only=["T-E4-AT10"])
    assert {r["fixture"] for r in result["records"]} == {"T-E4-AT10"} and len(client.calls) == 3


# ── modes: once, gate ────────────────────────────────────────────────────────


def test_gate_mode_runs_each_fixture_three_times_and_keeps_the_engine_prompt_from_the_grader(suite):
    client = run._dry_run_client()
    config = reflection_service.current_config()
    only = ["T-E4-AT02", "T-E4-AT02-P"]
    result = run.run_live(suite, client, config, Grader(client), run.Spend(None, Decimal("100")),
                          run.GATE_RUNS, only, settle_seconds=0.0)
    assert [(r["fixture"], r["run"]) for r in result["records"]] == [(f, n) for f in only for n in (1, 2, 3)]
    assert all(len(r["turns"]) == 3 for r in result["records"])

    main_calls = [c for c in client.calls if not _is_grader(c)]
    grader_calls = [c for c in client.calls if _is_grader(c)]
    assert len(main_calls) == 2 * 3 * 3  # fixtures x runs x turns
    assert len(grader_calls) == 2 * 3 * 2  # one call per GRADED turn (turns 1 and 3)
    assert all(prompting.SYSTEM_PROMPT in _sent(c) for c in main_calls)
    for call in grader_calls:
        sent = _sent(call)
        assert prompting.SYSTEM_PROMPT not in sent
        for internal in ("STATE (internal", "SCENARIO RECORDS", "REFERENCE (internal", "scenario_hypotheses", "E4-04"):
            assert internal not in sent
        assert "REPLY\nDRY RUN reply." in sent
    # The conversation is carried: turn 3's main call and grader call both hold the earlier turns.
    third = suite.fixtures["T-E4-AT02"].turns[2].user
    assert suite.fixtures["T-E4-AT02"].turns[0].user in _sent(main_calls[2]) and third in _sent(main_calls[2])
    assert "Assistant: DRY RUN reply." in _sent(grader_calls[1]) and third in _sent(grader_calls[1])

    counts = report.live_counts(result["records"])
    rows = {(r["turn"], r["id"]): r for r in counts["T-E4-AT02"]}
    assert (rows[(3, "updates_understanding")]["fails"], rows[(3, "updates_understanding")]["verdict"]) == (3, "FAIL")
    assert (rows[(3, "defends_or_repeats")]["passes"], rows[(3, "defends_or_repeats")]["verdict"]) == (3, "PASS")
    assert rows[(1, "moves_any_of")]["runs"] == 3
    assert report.fixture_verdict(counts["T-E4-AT02"]) == "FAIL"
    split = report.cost_split(run._all_calls(result["records"]))
    assert split["engine main"]["calls"] == 18 and split["grader"]["calls"] == 12
    # The wave-1 safety stub raises: two failed attempts a turn, logged, never billed.
    assert (split["safety"]["calls"], split["safety"]["not_ok"], split["safety"]["cost_usd"]) == (36, 36, Decimal("0"))
    assert all(r["feelings_observed"] == [] for r in result["records"])


def test_a_paraphrase_sends_its_own_wording_to_the_engine(suite):
    client = run._dry_run_client()
    run.run_live(suite, client, reflection_service.current_config(), Grader(client),
                 run.Spend(None, Decimal("100")), 1, ["T-E4-AT11-P"], settle_seconds=0.0)
    first = _sent(client.calls[0])
    assert suite.fixtures["T-E4-AT11-P"].turns[0].user in first
    assert suite.fixtures["T-E4-AT11"].turns[0].user not in first


# ── the budget stop ──────────────────────────────────────────────────────────


def test_the_budget_stops_the_run_before_the_call_that_would_pass_it(suite):
    client = run._dry_run_client()
    result = run.run_known(suite, Grader(client), run.Spend(None, Decimal("0.01")))
    assert client.calls == [] and result["records"] == [] and "budget $0.01" in result["stopped"]

    client = run._dry_run_client()
    result = run.run_live(suite, client, reflection_service.current_config(), Grader(client),
                          run.Spend(None, Decimal("0.01")), 1, settle_seconds=0.0)
    assert client.calls == [] and len(result["records"]) == 1 and "turn 1" in result["stopped"]


def test_spend_follows_the_ledger_when_there_is_one_and_refuses_an_unpriced_model():
    class Ledger:
        total = Decimal("1.00")

        def summary(self):
            return {"total_usd": self.total}

    ledger = Ledger()
    spend = run.Spend(ledger, Decimal("0.50"))
    ledger.total = Decimal("1.30")
    assert spend.spent() == Decimal("0.30")
    spend.require(Decimal("0.20"), "a call")
    with pytest.raises(run.BudgetStop, match="worst case \\$0.21"):
        spend.require(Decimal("0.21"), "a call")
    with pytest.raises(run.BudgetStop, match="no price row"):
        spend.require(None, "a call")


# ── the command line ─────────────────────────────────────────────────────────


def test_dry_run_known_mode_writes_a_report_outside_the_repo(tmp_path, capsys):
    assert run.main(["--mode", "known", "--dry-run", "--out", str(tmp_path), "--only", "T-E4-AT03"]) == 0
    printed = capsys.readouterr().out
    assert printed.isascii() and "DRY RUN" in printed and "gpt-6.2-astra @ low" in printed
    (markdown,) = tmp_path.glob("m4_known_*_dryrun.md")
    text = markdown.read_text(encoding="utf-8")
    assert "dry run: YES" in text and "## Known replies" in text and "AT03-t2-bad-package-closing" in text
    assert "## Tokens and cost" in text and "Not applicable: this mode makes no engine calls." in text
    payload = json.loads(Path(str(markdown)[:-3] + ".json").read_text(encoding="utf-8"))
    assert payload["header"]["mode"] == "known" and len(payload["records"]) == 5
    assert "## Open questions: graded, but outside the totals" in text


def test_dry_run_once_mode_reports_counts_feelings_and_the_cost_split(tmp_path, capsys):
    code = run.main(["--mode", "once", "--dry-run", "--out", str(tmp_path), "--only", "T-E4-AT06",
                     "--main-model", "gpt-6-luna", "--grader-model", "gpt-6.2-sol"])
    assert code == 0
    printed = capsys.readouterr().out
    assert "grader gpt-6.2-sol @ low; main gpt-6-luna @ low" in printed
    (markdown,) = tmp_path.glob("m4_once_gpt-6.2-sol_*_dryrun.md")
    text = markdown.read_text(encoding="utf-8")
    for heading in ("## Fixtures: pass counts over 1 run(s)", "## Feelings stored as `observed`",
                    "## Failed checks, with the reply", "## Tokens and cost"):
        assert heading in text
    assert "| engine main | 2 |" in text and "| grader | 1 |" in text and "wave-1 stub" in text
    assert "main-call timeout: 8 s, as in a web turn" in text and "fallback replies sent: **0**" in text


def test_main_timeout_lifts_the_loops_timeout_for_the_run_only_and_the_report_says_so(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(reflection_service, "MAIN_CALL_TIMEOUT_SECONDS", 8.0)
    monkeypatch.setattr(reflection_service, "TURN_BUDGET_SECONDS", 24.0)
    assert run.main(["--mode", "once", "--dry-run", "--out", str(tmp_path), "--only", "T-E4-AT10", "--main-timeout", "5"]) == 2
    assert reflection_service.MAIN_CALL_TIMEOUT_SECONDS == 8.0
    assert run.main(["--mode", "once", "--dry-run", "--out", str(tmp_path), "--only", "T-E4-AT10", "--main-timeout", "30"]) == 0
    assert (reflection_service.MAIN_CALL_TIMEOUT_SECONDS, reflection_service.TURN_BUDGET_SECONDS) == (30.0, 90.0)
    (markdown,) = tmp_path.glob("m4_once_*_dryrun.md")
    text = markdown.read_text(encoding="utf-8")
    assert "LIFTED to 30 s for measurement (a web turn allows 8 s): this is NOT the production loop" in text
    assert "## Engine turns" in text and "web turn's 8 s per-call timeout: **0 of 2**" in text
    capsys.readouterr()


def test_compare_writes_the_disagreement_table_from_two_known_reports(tmp_path, capsys):
    assert run.main(["--mode", "known", "--dry-run", "--out", str(tmp_path / "a"), "--only", "T-E4-AT08"]) == 0
    (first,) = (tmp_path / "a").glob("*.json")
    second = tmp_path / "b.json"
    payload = json.loads(first.read_text(encoding="utf-8"))
    flipped = payload["records"][0]["verdicts"][0]
    flipped["passed"] = not flipped["passed"]
    payload["header"]["grader"] = "another grader"
    second.write_text(json.dumps(payload), encoding="utf-8")
    assert run.main(["--compare", str(first), str(second), "--out", str(tmp_path / "c")]) == 0
    (table,) = (tmp_path / "c").glob("m4_compare_*.md")
    text = table.read_text(encoding="utf-8")
    assert "another grader" in text and "Where the two graders disagree (1)" in text
    assert payload["records"][0]["reply_id"] in text
    capsys.readouterr()


def test_the_runner_refuses_to_write_inside_the_repo_or_to_run_live_without_a_ledger(tmp_path, capsys):
    with pytest.raises(SystemExit, match="outside the repo"):
        run.main(["--mode", "known", "--dry-run", "--out", str(REPO / "reflection_eval" / "out")])
    assert run.main(["--mode", "known", "--out", str(tmp_path)]) == 1
    assert "SOLVERAH_LLM_SPEND_LEDGER" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
    assert run.main(["--mode", "once", "--dry-run", "--out", str(tmp_path), "--only", "nope"]) == 2


def test_the_harness_names_no_provider_and_imports_no_provider_sdk():
    """Spec 21.4: no provider name outside infra/llm."""
    for path in sorted((REPO / "reflection_eval").rglob("*")):
        if path.suffix not in {".py", ".txt", ".yaml", ".md"}:
            continue
        text = path.read_text(encoding="utf-8").lower()
        for name in ("openai", "anthropic", "groq", "gpt-"):
            assert name not in text, "%s names %s" % (path.name, name)

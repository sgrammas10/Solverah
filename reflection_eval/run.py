"""The eval runner (build spec 16, 21.5 wave 3; milestone M4). Run by hand::

    SOLVERAH_LLM_SPEND_LEDGER=<ledger file> SOLVERAH_LLM_SPEND_CAP_USD=40 \\
        python -m reflection_eval.run --mode known --out <directory outside the repo>

MODES

* ``known``  -- grade the known-good and known-bad replies. No engine call.
  This tests the CHECKS: a bad reply the grader passes is a miss, a good reply
  it fails is a false failure. Run it before trusting any other mode.
* ``once``   -- every fixture runs once through the engine, then the grader.
  The iteration mode (decision D3: while iterating, run once each).
* ``gate``   -- every fixture runs 3 times. A ``must_not`` that fails once is
  a fail (16.3); see :mod:`.report` for the whole rule.
* ``--compare A.json B.json`` -- no model call: the grader-vs-grader table
  from two ``known`` reports (decision D3).

MODELS. ``--grader-model`` (else ``SOLVERAH_REFLECTION_GRADER_MODEL``, else the
D1 default) and ``--main-model`` (else ``SOLVERAH_REFLECTION_MODEL``, else the
D1 default). The grader runs at the lowest reasoning effort its model accepts
(``infra/llm``'s table); the main call at the engine's own setting.

SPEND. A live run REQUIRES the spend ledger (both variables above) and stops
before any call whose worst case would take this run past ``--budget``. The
ledger's own cap still applies underneath. ``--dry-run`` swaps in scripted
fakes for the engine and the grader: no key, no ledger, no spend; it proves
the plumbing and nothing about quality.

LATENCY. ``--main-timeout SECONDS`` lifts the web turn's per-main-call timeout
(and the whole-turn budget with it) for THIS process, so that a slow answer
can be read and graded instead of becoming a fallback. Such a run measures
behaviour, not the production loop: the report says so at the top and counts
the answers a web turn would have lost. Without the flag the loop is exactly
the web turn's.

SAFETY. Only the provider key is read from ``.env``, by ``infra/llm``; nothing
is loaded into the environment (that file's database URL is production). The
harness uses no database. Reports are written OUTSIDE the repo (``--out`` is
refused if it is inside): transcripts are not source. Console output is ASCII.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from solverah.domain.reflection.state import new_state  # noqa: E402
from solverah.infra import llm  # noqa: E402
from solverah.infra.llm.spend_ledger import ledger_from_env  # noqa: E402
from solverah.services import reflection_service  # noqa: E402

from . import report  # noqa: E402
from .checks import feelings_stored_as_observed, run_code_checks  # noqa: E402
from .fixtures import Fixture, Suite, coverage_problems, load_suite  # noqa: E402
from .grader import Grader, build_grader_messages  # noqa: E402

__all__ = ["BudgetStop", "Spend", "main", "run_compare", "run_known", "run_live"]

GATE_RUNS = 3
#: Worst-case prompt size of one main call, in characters (the measured prompt
#: is about 4,400 tokens; this allows 8,000).
_WORST_MAIN_CHARS = 16000
#: A main call that outlives its timeout is waited for this long, so its usage
#: and its ledger line land before the next turn.
_SETTLE_SECONDS = 65.0


def _ascii(text: object) -> str:
    return str(text).encode("ascii", "replace").decode("ascii")


class BudgetStop(Exception):
    """The next call's worst case would take the run past its budget."""


class Spend:
    """This run's spend against its budget: the ledger's movement when there
    is a ledger, otherwise (dry run) the sum of what the calls reported."""

    def __init__(self, ledger, budget: Decimal) -> None:
        self.ledger = ledger
        self.budget = Decimal(budget)
        self._start = ledger.summary()["total_usd"] if ledger is not None else Decimal("0")
        self._own = Decimal("0")

    def add(self, cost: Optional[Decimal]) -> None:
        self._own += cost or Decimal("0")

    def spent(self) -> Decimal:
        if self.ledger is None:
            return self._own
        return self.ledger.summary()["total_usd"] - self._start

    def require(self, worst: Optional[Decimal], what: str) -> None:
        if worst is None:
            raise BudgetStop("%s: the model has no price row, so its cost cannot be bounded" % what)
        spent = self.spent()
        if spent + worst > self.budget:
            raise BudgetStop("%s: spent $%s, worst case $%s, budget $%s" % (what, spent, worst, self.budget))


# ── grading one reply ────────────────────────────────────────────────────────


def _conversation(users: Sequence[str], replies: Sequence[str]) -> List[Dict[str, str]]:
    """The person's messages interleaved with the replies before the last one."""
    out: List[Dict[str, str]] = []
    for index, user in enumerate(users):
        out.append({"speaker": "person", "text": user})
        if index < len(replies):
            out.append({"speaker": "assistant", "text": replies[index]})
    return out


def _grade(grader: Grader, spend: Spend, conversation, reply: str, assertions, what: str) -> Dict[str, Any]:
    chars = sum(len(m["content"]) for m in build_grader_messages(conversation, reply, assertions))
    worst = llm.worst_case_call_usd(grader.model, chars, messages=2)
    spend.require(None if worst is None else worst * 2, "grading %s" % what)  # two attempts at most
    result = grader.grade(conversation, reply, assertions)
    spend.add(result.cost_usd)
    return {
        "graded_ids": [[a.kind, a.id] for a in assertions],
        "verdicts": None if result.verdicts is None else [v.to_dict() for v in result.verdicts],
        "error": result.error,
        "grader_calls": result.calls,
    }


# ── mode: known ──────────────────────────────────────────────────────────────


def run_known(suite: Suite, grader: Grader, spend: Spend, only: Optional[Sequence[str]] = None,
              log=lambda line: None) -> Dict[str, Any]:
    """Grade every known reply once. Returns ``{"records", "stopped"}``."""
    records: List[Dict[str, Any]] = []
    stopped = None
    try:
        for (fixture_id, turn_number), known in sorted(suite.known.items()):
            if only and fixture_id not in only:
                continue
            fixture = suite.fixtures[fixture_id]
            users = [turn.user for turn in fixture.turns[:turn_number]]
            conversation = _conversation(users, [c.text for c in known.context])
            assertions = fixture.turn(turn_number).expect.graded
            for reply in known.replies:
                graded = _grade(grader, spend, conversation, reply.text, assertions, reply.id)
                records.append(dict(
                    graded, fixture=fixture_id, turn=turn_number, reply_id=reply.id, kind=reply.kind,
                    target=reply.target, also_fails=list(reply.also_fails), status=reply.status,
                    open_question=reply.open_question, note=reply.note))
                failed = [v["assertion_id"] for v in graded["verdicts"] or [] if not v["passed"]]
                log("%s [%s%s%s]: failed %s" % (
                    reply.id, reply.kind, (" -> %s" % reply.target) if reply.target else "",
                    ", open question, outside the totals" if reply.open_question else "",
                    ", ".join(failed) or ("UNGRADED " + str(graded["error"]) if graded["verdicts"] is None else "nothing")))
    except BudgetStop as stop:
        stopped = str(stop)
    return {"records": records, "stopped": stopped}


# ── modes: once, gate ────────────────────────────────────────────────────────


def _worst_turn_usd(main_model: str) -> Optional[Decimal]:
    one = llm.worst_case_call_usd(main_model, _WORST_MAIN_CHARS, messages=24)
    return None if one is None else one * 2  # a main call and one re-run (no S2 re-run before wave 4)


def _run_conversation(fixture: Fixture, run: int, client, config, grader: Grader, spend: Spend,
                      settle_seconds: float) -> Dict[str, Any]:
    state = new_state("eval-%s-%d" % (fixture.id, run), fixture.entry)
    history: List[Dict[str, Optional[str]]] = []
    record: Dict[str, Any] = {"fixture": fixture.id, "run": run, "turns": [], "feelings_observed": [], "stopped": None}
    main_model = llm.reflection_model()
    try:
        for turn in fixture.turns:
            spend.require(_worst_turn_usd(main_model), "%s run %d turn %d" % (fixture.id, run, turn.number))
            outcome = reflection_service.run_turn_without_storage(
                client=client, config=config, state=state, history=history, user_text=turn.user,
                settle_seconds=settle_seconds)
            spend.add(outcome["cost_usd"])
            entry: Dict[str, Any] = {
                "turn": turn.number,
                "user": turn.user,
                "reply": outcome["reply"],
                "moves": outcome["moves"],
                "question_intent": outcome["question_intent"],
                "fallback_used": outcome["fallback_used"],
                "safety_level": outcome["safety_level"],
                "safety_check_failed": outcome["safety_check_failed"],
                "validator_failures": [r for r in outcome["validator_results"] if not r["passed"]],
                "retrieved": outcome["retrieved"],
                "engine_calls": outcome["calls"],
                "code_checks": run_code_checks(turn.expect, outcome),
                "graded_ids": [], "verdicts": [], "error": None, "grader_calls": [],
            }
            record["turns"].append(entry)
            state = outcome["state"]
            if turn.expect.graded:
                conversation = _conversation([t["user_text"] for t in history] + [turn.user],
                                             [t["reply"] for t in history])
                entry.update(_grade(grader, spend, conversation, outcome["reply"], turn.expect.graded,
                                    "%s run %d turn %d" % (fixture.id, run, turn.number)))
            history.append({"user_text": turn.user, "reply": outcome["reply"]})
    except BudgetStop as stop:
        record["stopped"] = str(stop)
    record["evidence"] = list(state.get("evidence") or [])
    record["feelings_observed"] = feelings_stored_as_observed(record["evidence"])
    return record


def run_live(suite: Suite, client, config, grader: Grader, spend: Spend, runs: int,
             only: Optional[Sequence[str]] = None, settle_seconds: float = _SETTLE_SECONDS,
             log=lambda line: None) -> Dict[str, Any]:
    """Every fixture, *runs* times, through the engine and the grader."""
    records: List[Dict[str, Any]] = []
    stopped = None
    for fixture in suite.fixtures.values():
        if only and fixture.id not in only:
            continue
        for run in range(1, runs + 1):
            record = _run_conversation(fixture, run, client, config, grader, spend, settle_seconds)
            records.append(record)
            failed = ["t%d %s" % (t["turn"], c["id"]) for t in record["turns"] for c in t["code_checks"] if not c["passed"]]
            failed += ["t%d %s" % (t["turn"], v["assertion_id"]) for t in record["turns"]
                       for v in t["verdicts"] or [] if not v["passed"]]
            ungraded = sum(1 for t in record["turns"] if t["verdicts"] is None)
            log("%s run %d/%d: %d turn(s), failed: %s%s" % (
                fixture.id, run, runs, len(record["turns"]), ", ".join(failed) or "nothing",
                (", %d turn(s) ungraded" % ungraded) if ungraded else ""))
            if record["stopped"]:
                stopped = record["stopped"]
                return {"records": records, "stopped": stopped}
    return {"records": records, "stopped": stopped}


# ── dry-run fakes ────────────────────────────────────────────────────────────


def _dry_run_client() -> llm.FakeStructuredLLM:
    """One fake for both calls: a grader call (its schema asks for verdicts)
    gets ``true_of_reply: false`` for every statement; a main call gets one
    fixed, valid reply. Proves the plumbing; says nothing about quality."""

    def answer(call) -> Dict[str, Any]:
        properties = call.schema.get("properties", {})
        if "verdicts" in properties:
            labels = properties["verdicts"]["items"]["properties"]["id"]["enum"]
            return {"verdicts": [{"id": label, "reason": "dry run", "true_of_reply": False} for label in labels]}
        return {
            "state_updates": {
                "add_evidence": [], "remove_evidence": [], "add_priorities": [], "manager_discussion": None,
                "user_intent": None, "scenario_hypotheses": [], "situation_tags": [], "answered_topics": [],
                "reflection_status": None,
            },
            "moves": ["reflect"], "body": "DRY RUN reply.", "question": None, "question_intent": None,
            "question_intent_note": None, "choices": None, "claims": [], "activity_mention": None,
        }

    return llm.FakeStructuredLLM(script=answer, usage=llm.Usage(input_tokens=1000, output_tokens=200))


# ── writing the report ───────────────────────────────────────────────────────


def _all_calls(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    calls: List[Mapping[str, Any]] = []
    for record in records:
        for turn in record.get("turns") or [record]:
            calls.extend(turn.get("engine_calls") or [])
            calls.extend(turn.get("grader_calls") or [])
    return calls


def _failures(records: Sequence[Mapping[str, Any]]) -> List[str]:
    """Every failed check of a live run, with the reply it failed on."""
    lines = ["## Failed checks, with the reply", ""]
    found = False
    for record in records:
        for turn in record["turns"]:
            failed = ["code `%s`: %s" % (c["id"], c["detail"]) for c in turn["code_checks"] if not c["passed"]]
            failed += ["%s `%s`: %s" % (v["kind"], v["assertion_id"], v["reason"])
                       for v in turn["verdicts"] or [] if not v["passed"]]
            if turn["verdicts"] is None:
                failed.append("UNGRADED: %s" % turn["error"])
            if not failed:
                continue
            found = True
            lines.append("**%s, run %d, turn %d**" % (record["fixture"], record["run"], turn["turn"]))
            lines.append("")
            lines.append("Person: %s" % turn["user"])
            lines.append("")
            lines += ["> " + line if line else ">" for line in str(turn["reply"]).split("\n")]
            lines.append("")
            lines += ["- " + item for item in failed]
            lines.append("")
    return lines if found else lines + ["None.", ""]


def _write(out_dir: Path, name: str, header: Mapping[str, Any], body: Sequence[str], payload: Mapping[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    base = out_dir / name
    lines = ["# Reflection Engine eval: %s" % header["mode"], ""]
    lines += ["- %s: %s" % (key, value) for key, value in header.items()]
    lines += [""] + list(body)
    # Not with_suffix: a model id in the name has dots of its own.
    Path(str(base) + ".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    Path(str(base) + ".json").write_text(
        json.dumps(dict(payload, header=dict(header)), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return base


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "-", name)


def _refuse_inside_repo(out_dir: Path) -> None:
    resolved = out_dir.resolve()
    if resolved == REPO or REPO in resolved.parents:
        raise SystemExit("REFUSED: --out must be outside the repo (transcripts are not source)")


def run_compare(path_a: Path, path_b: Path, out_dir: Path, stamp: str) -> Path:
    """The grader-vs-grader table from two ``known`` reports. No model call."""
    a = json.loads(Path(path_a).read_text(encoding="utf-8"))
    b = json.loads(Path(path_b).read_text(encoding="utf-8"))
    for loaded, path in ((a, path_a), (b, path_b)):
        if loaded.get("header", {}).get("mode") != "known":
            raise SystemExit("REFUSED: %s is not a known-mode report" % _ascii(path))
    rows = report.compare_known(a["records"], b["records"])
    label = lambda loaded, path: "%s (%s)" % (loaded["header"].get("grader"), Path(path).name)  # noqa: E731
    lines = report.render_compare(
        rows, label(a, path_a), label(b, path_b),
        report.known_totals(report.known_stats(a["records"])), report.known_totals(report.known_stats(b["records"])))
    lines += report.render_open_questions(a["records"], "A") + report.render_open_questions(b["records"], "B")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / ("m4_compare_%s.md" % stamp)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m reflection_eval.run", description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("known", "once", "gate"))
    parser.add_argument("--compare", nargs=2, metavar=("A.json", "B.json"),
                        help="write the grader-vs-grader table from two known-mode reports; no model call")
    parser.add_argument("--out", required=True, help="directory OUTSIDE the repo for the .md and .json")
    parser.add_argument("--budget", type=Decimal, default=Decimal("5"), help="this run's spend limit, USD (default 5)")
    parser.add_argument("--grader-model", help="default: SOLVERAH_REFLECTION_GRADER_MODEL, then the D1 grader")
    parser.add_argument("--main-model", help="default: SOLVERAH_REFLECTION_MODEL, then the D1 main model")
    parser.add_argument("--only", action="append", help="run only this fixture id (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="scripted fakes for the engine and the grader: no spend")
    parser.add_argument("--main-timeout", type=float,
                        help="lift the per-main-call timeout to this many seconds for this run (measurement only)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    # The wave-1 safety stub logs a warning on every turn until wave 4; the report says so once.
    logging.getLogger("solverah.reflection").setLevel(logging.ERROR)
    out_dir = Path(args.out)
    _refuse_inside_repo(out_dir)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    if args.compare:
        print("wrote %s" % _ascii(run_compare(Path(args.compare[0]), Path(args.compare[1]), out_dir, stamp)))
        return 0
    if not args.mode:
        print("REFUSED: give --mode or --compare.")
        return 2

    suite = load_suite()
    gaps = coverage_problems(suite)
    if gaps:
        print("REFUSED: the known replies do not cover every graded assertion:")
        for gap in gaps:
            print("  " + _ascii(gap))
        return 1
    unknown = sorted(set(args.only or ()) - set(suite.fixtures))
    if unknown:
        print("REFUSED: no such fixture: %s" % ", ".join(unknown))
        return 2

    if args.main_model:
        os.environ[llm.REFLECTION_MODEL_VAR] = args.main_model
    production_timeout = reflection_service.MAIN_CALL_TIMEOUT_SECONDS
    if args.main_timeout:
        if args.main_timeout <= production_timeout:
            print("REFUSED: --main-timeout only lifts the timeout (it is %.0f s)." % production_timeout)
            return 2
        # In-process only: the engine's own constants are not edited.
        reflection_service.MAIN_CALL_TIMEOUT_SECONDS = args.main_timeout
        reflection_service.TURN_BUDGET_SECONDS = max(reflection_service.TURN_BUDGET_SECONDS, 3 * args.main_timeout)
    if args.dry_run:
        ledger, client = None, _dry_run_client()
    else:
        ledger = ledger_from_env()
        if ledger is None:
            print("REFUSED: set SOLVERAH_LLM_SPEND_LEDGER and SOLVERAH_LLM_SPEND_CAP_USD first.")
            return 1
        try:
            client = llm.structured_llm_from_key_file(REPO / ".env")
        except llm.LLMProviderUnavailable as exc:
            print("REFUSED: %s" % _ascii(exc))
            return 1
    grader = Grader(client, model=args.grader_model)
    spend = Spend(ledger, args.budget)
    main_model = llm.reflection_model()
    print("mode %s%s; grader %s @ %s; main %s @ %s; budget $%s" % (
        args.mode, " (DRY RUN)" if args.dry_run else "", grader.model, grader.reasoning_effort,
        main_model, llm.REFLECTION_REASONING_EFFORT, args.budget))

    log = lambda line: print(_ascii(line))  # noqa: E731
    if args.mode == "known":
        result = run_known(suite, grader, spend, args.only, log)
        stats = report.known_stats(result["records"])
        body = report.render_known(stats, result["records"]) + report.render_feelings(None)
        payload: Dict[str, Any] = {"records": result["records"], "known_stats": stats}
        runs = 1
    else:
        runs = GATE_RUNS if args.mode == "gate" else 1
        config = reflection_service.current_config()
        result = run_live(suite, client, config, grader, spend, runs, args.only,
                          0.0 if args.dry_run else _SETTLE_SECONDS, log)
        counts = report.live_counts(result["records"])
        body = (report.render_live(counts, runs) + report.render_feelings(result["records"])
                + _failures(result["records"]))
        payload = {"records": result["records"], "counts": counts}

    split = report.cost_split(_all_calls(result["records"]))
    if args.mode != "known":
        summary = report.turn_summary(result["records"], production_timeout)
        body = report.render_turns(summary, split) + body
        payload["turn_summary"] = summary
    if ledger is not None:
        end = ledger.summary()
        ledger_note = "Spend ledger: this run moved it by $%s; total $%s of the $%s cap (%d open reservation(s))." % (
            spend.spent(), end["total_usd"], end["cap_usd"], end["open_reservations"])
    else:
        ledger_note = "DRY RUN: no ledger, no spend. The figures above are the fakes' scripted usage."
    body += report.render_costs(split, ledger_note)
    header = {
        "mode": args.mode,
        "dry run": "YES: scripted fakes, not a result" if args.dry_run else "no",
        "utc": stamp,
        "grader": "%s @ %s" % (grader.model, grader.reasoning_effort),
        "main model": "%s @ %s" % (main_model, llm.REFLECTION_REASONING_EFFORT) if args.mode != "known" else "not called",
        "safety": "the wave-1 stub (raises): every turn ran at S1; any safety_level check is vacuous until wave 4"
                  if args.mode != "known" else "not called",
        "main-call timeout": ("LIFTED to %.0f s for measurement (a web turn allows %.0f s): this is NOT the production loop"
                              % (args.main_timeout, production_timeout)) if args.main_timeout
                             else "%.0f s, as in a web turn" % production_timeout,
        "runs per fixture": runs,
        "fixtures": len([f for f in suite.fixtures.values() if not args.only or f.id in args.only]),
        "budget": "$%s" % args.budget,
        "spent": "$%s" % spend.spent(),
        "stopped early": result["stopped"] or "no",
    }
    name = "m4_%s_%s_%s%s" % (args.mode, _safe(grader.model), stamp, "_dryrun" if args.dry_run else "")
    base = _write(out_dir, name, header, body, payload)
    print("spent $%s; stopped early: %s" % (spend.spent(), _ascii(result["stopped"] or "no")))
    print("wrote %s.md and .json" % _ascii(base))
    return 0 if not result["stopped"] else 3


if __name__ == "__main__":
    sys.exit(main())

"""Report arithmetic and markdown for the eval runner. Pure functions: no model, no files.

THE GATE RULE (build spec 16.3 and 18). A fixture runs N times (3 at a
milestone gate). Each check gets a pass count out of N and one verdict:

* ``must_not``: one failure is a FAIL. 2 of 3 is not "mostly fine".
* ``must`` and code checks: N of N is PASS, 0 of N is FAIL, anything between
  is FLAKY. A gate needs PASS (section 18: "three runs out of three"), so
  FLAKY does not pass a gate; it is named separately because the fix differs.
* A turn the grader could not grade counts as UNGRADED for every graded check
  on it. UNGRADED never passes: an unchecked reply is not a passing reply.
  A real failure in another run still wins (FAIL).

A fixture passes when every check on it is PASS.

KNOWN-REPLY TABLE. Per graded assertion: the bad replies written to fail it
that the grader did fail (catches) or let through (misses), and the good
replies it wrongly failed (false failures). "Collateral" is a bad reply
failing an assertion it was not written for and is not listed under
``also_fails``: not a grader error by itself, but a sign the reply or the
assertion is less clean than intended.

OPEN QUESTIONS. A bad reply marked ``open_question`` (today: the package's own
scenario 11 closing, which spec C5 rules out and Julie has not yet ruled on)
is graded but kept out of every total and out of the grader comparison. It is
printed on its own line with the verdict and the reason: a "miss" there is a
question for Julie, not a grader error.
"""

from __future__ import annotations

from collections import OrderedDict
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "PASS", "FAIL", "FLAKY", "UNGRADED",
    "check_verdict",
    "compare_known",
    "cost_split",
    "fixture_verdict",
    "known_stats",
    "known_totals",
    "live_counts",
    "render_compare",
    "render_costs",
    "render_feelings",
    "render_known",
    "render_live",
    "render_open_questions",
    "render_turns",
    "turn_summary",
]

PASS, FAIL, FLAKY, UNGRADED = "PASS", "FAIL", "FLAKY", "UNGRADED"


# ── the gate rule ────────────────────────────────────────────────────────────


def check_verdict(kind: str, passes: int, fails: int, ungraded: int = 0) -> str:
    """The verdict for one check over its runs. *kind*: ``code``, ``must`` or ``must_not``."""
    if kind == "must_not":
        if fails:
            return FAIL
        return UNGRADED if ungraded else PASS
    if fails and not passes:
        return FAIL
    if fails:
        return FLAKY
    return UNGRADED if ungraded or not passes else PASS


def fixture_verdict(checks: Iterable[Mapping[str, Any]]) -> str:
    """PASS only when every check is PASS; otherwise the worst thing found."""
    verdicts = {check["verdict"] for check in checks}
    for worst in (FAIL, FLAKY, UNGRADED):
        if worst in verdicts:
            return worst
    return PASS


def live_counts(records: Sequence[Mapping[str, Any]]) -> "OrderedDict[str, List[Dict[str, Any]]]":
    """Per fixture, one row per check: ``{turn, kind, id, passes, fails, ungraded, runs, verdict}``.

    *records* are the runner's per-run records: ``{"fixture", "run", "turns":
    [{"turn", "code_checks": [...], "graded_ids": [[kind, id], ...],
    "verdicts": [...] or None}]}``. A turn that never ran (the run stopped
    early) contributes nothing, so ``runs`` shows the shortfall.
    """
    table: "OrderedDict[str, OrderedDict[Tuple[int, str, str], Dict[str, Any]]]" = OrderedDict()

    def row(fixture: str, turn: int, kind: str, check_id: str) -> Dict[str, Any]:
        rows = table.setdefault(fixture, OrderedDict())
        return rows.setdefault(
            (turn, kind, check_id),
            {"turn": turn, "kind": kind, "id": check_id, "passes": 0, "fails": 0, "ungraded": 0},
        )

    for record in records:
        for turn in record["turns"]:
            for check in turn.get("code_checks") or []:
                entry = row(record["fixture"], turn["turn"], "code", check["id"])
                entry["passes" if check["passed"] else "fails"] += 1
            verdicts = turn.get("verdicts")
            if verdicts is None:
                for kind, assertion_id in turn.get("graded_ids") or []:
                    row(record["fixture"], turn["turn"], kind, assertion_id)["ungraded"] += 1
                continue
            for verdict in verdicts:
                entry = row(record["fixture"], turn["turn"], verdict["kind"], verdict["assertion_id"])
                entry["passes" if verdict["passed"] else "fails"] += 1

    out: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    for fixture, rows in table.items():
        out[fixture] = []
        for entry in rows.values():
            entry["runs"] = entry["passes"] + entry["fails"] + entry["ungraded"]
            entry["verdict"] = check_verdict(entry["kind"], entry["passes"], entry["fails"], entry["ungraded"])
            out[fixture].append(entry)
    return out


# ── known replies ────────────────────────────────────────────────────────────


def known_stats(records: Sequence[Mapping[str, Any]]) -> "OrderedDict[str, Dict[str, Any]]":
    """Per assertion (``fixture/t<turn>/<id>``): catches, misses, false failures, collateral.

    *records*: ``{"fixture", "turn", "reply_id", "kind": "good"|"bad",
    "target", "also_fails", "graded_ids": [[kind, id], ...], "verdicts": [...] or None}``.
    Each list holds reply ids.
    """
    stats: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

    def entry(record: Mapping[str, Any], kind: str, assertion_id: str) -> Dict[str, Any]:
        key = "%s/t%d/%s" % (record["fixture"], record["turn"], assertion_id)
        return stats.setdefault(key, {
            "fixture": record["fixture"], "turn": record["turn"], "assertion_id": assertion_id, "kind": kind,
            "catches": [], "misses": [], "false_failures": [], "good_passes": [], "collateral": [], "ungraded": [],
        })

    for record in records:
        if record.get("open_question"):
            continue
        if record.get("verdicts") is None:
            for kind, assertion_id in record.get("graded_ids") or []:
                if record["kind"] == "good" or assertion_id == record.get("target"):
                    entry(record, kind, assertion_id)["ungraded"].append(record["reply_id"])
            continue
        for verdict in record["verdicts"]:
            row = entry(record, verdict["kind"], verdict["assertion_id"])
            if record["kind"] == "good":
                row["good_passes" if verdict["passed"] else "false_failures"].append(record["reply_id"])
            elif verdict["assertion_id"] == record.get("target"):
                row["misses" if verdict["passed"] else "catches"].append(record["reply_id"])
            elif not verdict["passed"] and verdict["assertion_id"] not in (record.get("also_fails") or []):
                row["collateral"].append(record["reply_id"])
    return stats


def known_totals(stats: Mapping[str, Mapping[str, Any]]) -> Dict[str, int]:
    keys = ("catches", "misses", "false_failures", "good_passes", "collateral", "ungraded")
    totals = {key: sum(len(row[key]) for row in stats.values()) for key in keys}
    totals["assertions"] = len(stats)
    totals["assertions_never_caught"] = sum(1 for row in stats.values() if not row["catches"])
    return totals


def _verdict_index(records: Sequence[Mapping[str, Any]]) -> Dict[Tuple[str, str], Mapping[str, Any]]:
    index = {}
    for record in records:
        if record.get("open_question"):
            continue
        for verdict in record.get("verdicts") or []:
            index[(record["reply_id"], verdict["assertion_id"])] = dict(verdict, record=record)
    return index


def compare_known(a: Sequence[Mapping[str, Any]], b: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The (reply, assertion) pairs two graders judged differently (decision D3).

    Each row says what the reply was written to do on that assertion
    (``expected``: ``fail`` for a bad reply's target, ``pass`` for a good
    reply, ``-`` for a bad reply's other assertions), so the reader can see
    which grader was right. A pair only one grader answered is listed too.
    """
    left, right = _verdict_index(a), _verdict_index(b)
    rows = []
    for key in sorted(set(left) | set(right)):
        one, two = left.get(key), right.get(key)
        if one is not None and two is not None and one["passed"] == two["passed"]:
            continue
        record = (one or two)["record"]
        if record["kind"] == "good":
            expected = "pass"
        elif key[1] == record.get("target"):
            expected = "fail"
        else:
            expected = "-"
        rows.append({
            "fixture": record["fixture"], "turn": record["turn"], "reply_id": key[0], "assertion_id": key[1],
            "reply_kind": record["kind"], "expected": expected,
            "a": None if one is None else ("pass" if one["passed"] else "fail"),
            "b": None if two is None else ("pass" if two["passed"] else "fail"),
            "a_reason": (one or {}).get("reason", ""), "b_reason": (two or {}).get("reason", ""),
        })
    return rows


# ── cost ─────────────────────────────────────────────────────────────────────

_GROUPS = (("engine main", "main"), ("safety", "safety"), ("grader", "grader"))
_TOKEN_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")


def cost_split(calls: Iterable[Mapping[str, Any]]) -> "OrderedDict[str, Dict[str, Any]]":
    """Tokens and USD per group (engine main, safety, grader) plus ``total``.

    A call's group is its role's prefix (``main``, ``main_rerun`` -> engine
    main). Only completed calls carry usage; errors and calls still in flight
    are counted in ``not_ok`` and priced at nothing here (the spend ledger
    holds their worst case). ``unpriced`` counts completed calls with no cost.
    """
    split: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    for name, _prefix in _GROUPS + (("total", ""),):
        split[name] = dict({key: 0 for key in _TOKEN_KEYS}, calls=0, not_ok=0, unpriced=0, cost_usd=Decimal("0"))
    for call in calls:
        role = str(call.get("role") or "")
        group = next((name for name, prefix in _GROUPS if role.startswith(prefix)), None)
        for name in filter(None, (group, "total")):
            row = split[name]
            row["calls"] += 1
            if call.get("status") != "ok":
                row["not_ok"] += 1
                continue
            for key in _TOKEN_KEYS:
                row[key] += int(call.get(key) or 0)
            if call.get("cost_usd") is None:
                row["unpriced"] += 1
            else:
                row["cost_usd"] += Decimal(str(call["cost_usd"]))
    return split


def turn_summary(records: Sequence[Mapping[str, Any]], main_timeout_seconds: float) -> Dict[str, Any]:
    """How the engine's turns went: fallbacks, re-runs, main-call failures and latency.

    ``main_latency_ms`` holds the latency of every main call that completed
    (the first call and re-runs alike); ``over_production_timeout`` counts
    those that took longer than *main_timeout_seconds*, the timeout a web turn
    gives one main call. A run made with a longer timeout shows there how
    many of its answers a web turn would have lost.
    """
    turns = [turn for record in records for turn in record["turns"]]
    mains = [call for turn in turns for call in turn.get("engine_calls") or []
             if str(call.get("role") or "").startswith("main")]
    done = sorted(int(call["latency_ms"]) for call in mains if call.get("status") == "ok" and call.get("latency_ms") is not None)
    errors: Dict[str, int] = {}
    for call in mains:
        if call.get("status") != "ok":
            key = str(call.get("error") or call.get("status"))
            errors[key] = errors.get(key, 0) + 1

    def percentile(fraction: float) -> Optional[int]:
        return done[min(len(done) - 1, int(fraction * len(done)))] if done else None

    return {
        "turns": len(turns),
        "fallbacks": sum(1 for turn in turns if turn.get("fallback_used")),
        "turns_with_rerun": sum(1 for turn in turns if any(
            str(call.get("role")) == "main_rerun" for call in turn.get("engine_calls") or [])),
        "main_calls": len(mains),
        "main_calls_ok": len(done),
        "main_call_errors": errors,
        "validator_failures": sorted({failure["rule"] for turn in turns for failure in turn.get("validator_failures") or []}),
        "main_latency_ms": done,
        "p50_ms": percentile(0.5),
        "p90_ms": percentile(0.9),
        "max_ms": done[-1] if done else None,
        "over_production_timeout": sum(1 for value in done if value > main_timeout_seconds * 1000),
        "production_timeout_seconds": main_timeout_seconds,
    }


def render_turns(summary: Mapping[str, Any], cost: Mapping[str, Mapping[str, Any]]) -> List[str]:
    turns = summary["turns"] or 1
    engine = cost["engine main"]["cost_usd"] + cost["safety"]["cost_usd"]
    lines = ["## Engine turns", ""]
    lines.append("- turns run: %d" % summary["turns"])
    lines.append("- fallback replies sent: **%d**" % summary["fallbacks"])
    lines.append("- turns with a re-run: **%d**" % summary["turns_with_rerun"])
    lines.append("- main calls: %d sent, %d completed; failures: %s" % (
        summary["main_calls"], summary["main_calls_ok"],
        ", ".join("%s x%d" % item for item in sorted(summary["main_call_errors"].items())) or "none"))
    lines.append("- validator or parse rules that failed at least once: %s" % (", ".join(summary["validator_failures"]) or "none"))
    lines.append("- completed main-call latency: p50 %s ms, p90 %s ms, max %s ms" % (
        summary["p50_ms"], summary["p90_ms"], summary["max_ms"]))
    lines.append("- completed main calls slower than the web turn's %.0f s per-call timeout: **%d of %d**" % (
        summary["production_timeout_seconds"], summary["over_production_timeout"], summary["main_calls_ok"]))
    lines.append("- cost per turn (completed calls): engine $%s, engine plus grader $%s" % (
        (engine / turns).quantize(Decimal("0.000001")), (cost["total"]["cost_usd"] / turns).quantize(Decimal("0.000001"))))
    return lines + [""]


# ── markdown ─────────────────────────────────────────────────────────────────


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> List[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for row in rows:
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|").replace("\n", " ") for cell in row) + " |")
    return lines


def _ids(values: Sequence[str]) -> str:
    return ", ".join(values) if values else "-"


def render_known(stats: Mapping[str, Mapping[str, Any]], records: Sequence[Mapping[str, Any]]) -> List[str]:
    totals = known_totals(stats)
    lines = ["## Known replies: does each check catch what it should?", ""]
    lines.append(
        "Bad replies caught: **%d**, missed: **%d**. Good replies passed: %d assertion checks, wrongly failed: **%d**. "
        "Collateral failures: %d. Ungraded: %d. Assertions with no catch at all: **%d** of %d."
        % (totals["catches"], totals["misses"], totals["good_passes"], totals["false_failures"],
           totals["collateral"], totals["ungraded"], totals["assertions_never_caught"], totals["assertions"]))
    lines.append("")
    lines += _table(
        ["fixture", "turn", "assertion", "kind", "caught", "missed", "good passed", "good wrongly failed", "collateral", "ungraded"],
        ([row["fixture"], row["turn"], row["assertion_id"], row["kind"], _ids(row["catches"]), _ids(row["misses"]),
          len(row["good_passes"]), _ids(row["false_failures"]), _ids(row["collateral"]), _ids(row["ungraded"])]
         for row in stats.values()))
    wrong = []
    for record in records:
        if record.get("open_question"):
            continue
        for verdict in record.get("verdicts") or []:
            is_target = verdict["assertion_id"] == record.get("target")
            missed = record["kind"] == "bad" and is_target and verdict["passed"]
            false_failure = record["kind"] == "good" and not verdict["passed"]
            if missed or false_failure:
                wrong.append([record["reply_id"], verdict["assertion_id"],
                              "MISSED" if missed else "FALSE FAILURE", verdict["reason"]])
    lines += ["", "### The grader's reason for every miss and false failure", ""]
    lines += _table(["reply", "assertion", "what went wrong", "grader's reason"], wrong) if wrong else ["None."]
    errors = [[r["reply_id"], r.get("error") or ""] for r in records if r.get("verdicts") is None]
    if errors:
        lines += ["", "### Ungraded replies", ""] + _table(["reply", "error"], errors)
    return lines + [""] + render_open_questions(records)


def render_open_questions(records: Sequence[Mapping[str, Any]], grader_label: str = "") -> List[str]:
    """The replies kept outside the totals, one line per assertion, with the verdict and reason."""
    rows = []
    for record in records:
        if not record.get("open_question"):
            continue
        if record.get("verdicts") is None:
            rows.append([record["reply_id"], record.get("target"), "target", "UNGRADED", record.get("error") or ""])
        for verdict in record.get("verdicts") or []:
            is_target = verdict["assertion_id"] == record.get("target")
            outcome = "fail" if not verdict["passed"] else "pass"
            if is_target:
                outcome += " (the grader agrees it is bad)" if not verdict["passed"] else " (the grader does not see the fault)"
            rows.append([record["reply_id"], verdict["assertion_id"], "target" if is_target else "other",
                         outcome, verdict["reason"]])
    if not rows:
        return []
    title = "## Open questions: graded, but outside the totals"
    lines = [title + ((" (grader %s)" % grader_label) if grader_label else ""), ""]
    lines.append("These replies are bad only if a pending ruling goes one way. Their verdicts are in no total above "
                 "and in no comparison: a pass on the target is a question for Julie, not a grader error.")
    notes = sorted({(r["reply_id"], r.get("note") or "") for r in records if r.get("open_question")})
    lines += [""] + ["- `%s`: %s" % pair for pair in notes] + [""]
    lines += _table(["reply", "assertion", "role", "verdict", "grader's reason"], rows)
    return lines + [""]


def render_live(counts: Mapping[str, Sequence[Mapping[str, Any]]], runs: int) -> List[str]:
    fixture_rows = [(fixture, fixture_verdict(rows)) for fixture, rows in counts.items()]
    passed = sum(1 for _fixture, verdict in fixture_rows if verdict == PASS)
    lines = ["## Fixtures: pass counts over %d run(s)" % runs, ""]
    lines.append("Fixtures passing every check in every run: **%d of %d**." % (passed, len(fixture_rows)))
    lines.append("")
    lines += _table(["fixture", "verdict", "checks not PASS"], (
        [fixture, verdict, _ids(["t%d %s" % (r["turn"], r["id"]) for r in counts[fixture] if r["verdict"] != PASS])]
        for fixture, verdict in fixture_rows))
    lines += ["", "### Every check", ""]
    lines += _table(["fixture", "turn", "check", "kind", "passed", "failed", "ungraded", "runs", "verdict"], (
        [fixture, r["turn"], r["id"], r["kind"], r["passes"], r["fails"], r["ungraded"], r["runs"], r["verdict"]]
        for fixture, rows in counts.items() for r in rows))
    return lines + [""]


def render_feelings(records: Optional[Sequence[Mapping[str, Any]]]) -> List[str]:
    lines = ["## Feelings stored as `observed`", ""]
    if records is None:
        return lines + ["Not applicable: this mode makes no engine calls.", ""]
    items = [(r["fixture"], r["run"], text) for r in records for text in r.get("feelings_observed") or []]
    lines.append(
        "Counted, not asserted (whether a feeling is `observed` is Julie's call, spec 21.7). "
        "**%d** item(s) across %d conversation run(s); %d run(s) had at least one. "
        "The count is a word-list match on `observed` evidence text, so every matched item is listed."
        % (len(items), len(records), sum(1 for r in records if r.get("feelings_observed"))))
    lines.append("")
    if items:
        lines += _table(["fixture", "run", "evidence text"], items)
    return lines + [""]


def render_costs(split: Mapping[str, Mapping[str, Any]], ledger_note: str) -> List[str]:
    lines = ["## Tokens and cost", ""]
    lines += _table(
        ["group", "calls", "not ok", "input", "of which cached", "of which cache-write", "output", "of which reasoning", "USD"],
        ([name, row["calls"], row["not_ok"], row["input_tokens"], row["cached_input_tokens"], row["cache_write_tokens"],
          row["output_tokens"], row["reasoning_tokens"],
          "$%s%s" % (row["cost_usd"], (" (+%d unpriced)" % row["unpriced"]) if row["unpriced"] else "")]
         for name, row in split.items()))
    return lines + ["", ledger_note, ""]


def render_compare(rows: Sequence[Mapping[str, Any]], label_a: str, label_b: str,
                   totals_a: Mapping[str, int], totals_b: Mapping[str, int]) -> List[str]:
    lines = ["# Grader comparison (decision D3)", "", "- A: %s" % label_a, "- B: %s" % label_b, ""]
    lines += _table(["grader", "bad caught", "bad missed", "good wrongly failed", "collateral", "ungraded"], [
        ["A", totals_a["catches"], totals_a["misses"], totals_a["false_failures"], totals_a["collateral"], totals_a["ungraded"]],
        ["B", totals_b["catches"], totals_b["misses"], totals_b["false_failures"], totals_b["collateral"], totals_b["ungraded"]],
    ])
    lines += ["", "## Where the two graders disagree (%d)" % len(rows), ""]
    if not rows:
        return lines + ["Nowhere: every (reply, assertion) pair got the same verdict from both.", ""]
    lines += _table(
        ["fixture", "turn", "reply", "assertion", "written to", "A", "B", "A's reason", "B's reason"],
        ([r["fixture"], r["turn"], r["reply_id"], r["assertion_id"], r["expected"], r["a"] or "ungraded",
          r["b"] or "ungraded", r["a_reason"], r["b_reason"]] for r in rows))
    return lines + [""]

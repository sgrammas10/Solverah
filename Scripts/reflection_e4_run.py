"""The paid M2 run: Entry 4's twelve scenario openings through the REAL turn loop.

Each scenario's "Employee entry:" line is sent as ONE turn of a fresh ``ge4``
conversation, through ``reflection_service._Turn`` -- the same code path a web
turn takes (retrieval, the Appendix A prompt, the config-built strict schema,
the parallel safety call, the default validators V1-V6 and V8, the re-run and
the fallback, the 8 s / 24 s budgets) -- without the database phases around it.

The safety classifier is still the wave-1 stub that raises, so every turn logs
a failed safety check and continues at S1. That is expected until wave 4.

Rules this script keeps (the ``reflection_smoke.py`` pattern):

* **No database.** ``_Turn`` holds no database state; nothing is read or written.
* **The spend ledger is mandatory**, and the run has its own budget
  (``--budget``, default $3): before each turn it stops if the run's spend plus
  one turn's worst case would pass it.
* **Only the key is read from .env**, with ``dotenv_values``; nothing is
  loaded into the environment (the file's ``DATABASE_URL`` is production). The
  key is never printed, logged or written.

Usage (from the repo root, Git Bash)::

    pdftotext -enc UTF-8 -layout reflection_engine_docs/scenario4/scenario4.pdf <tmp>/s4.txt
    SOLVERAH_LLM_SPEND_LEDGER=<ledger> SOLVERAH_LLM_SPEND_CAP_USD=40 \\
        python Scripts/reflection_e4_run.py --entries-text <tmp>/s4.txt --out <dir outside the repo>

Writes ``wave2_e4_<UTC>.md`` and ``.json`` to ``--out``. It records; it does not
grade. Console output is ASCII.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import re
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from dotenv import dotenv_values  # noqa: E402

from solverah.domain.reflection.output import parse_main_output  # noqa: E402
from solverah.domain.reflection.safety import SAFETY_RESULT_SCHEMA  # noqa: E402
from solverah.domain.reflection.state import new_state  # noqa: E402
from solverah.infra.llm import call_role, current_call_role  # noqa: E402
from solverah.infra.llm.openai_structured import STRUCTURED_MAX_OUTPUT_TOKENS, OpenAIStructuredLLM  # noqa: E402
from solverah.infra.llm.pricing import CACHE_WRITE_MULTIPLIER, price_row  # noqa: E402
from solverah.infra.llm.spend_ledger import ledger_from_env  # noqa: E402
from solverah.services import reflection_service  # noqa: E402

ENTRY = "ge4"
_HEADING = re.compile(r"^\s*(\d{2}) \| (.+?)\s*$")
_ENTRY_LINE = re.compile(r"^\s*Employee entry:\s*(.*)$")
#: Worst-case input tokens for one main call (the measured prompt is ~4.4k).
_WORST_INPUT_TOKENS = 8000


def _ascii(text: object, secret: str = "") -> str:
    message = str(text).replace(secret, "<redacted>") if secret else str(text)
    return message.encode("ascii", "replace").decode("ascii")


def read_entries(path: Path):
    """[(number, title, employee entry)] from ``pdftotext -layout`` output.

    The entry is the text after "Employee entry:" up to the next blank line;
    a line the layout wrapped is joined back with one space.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    entries, current = [], None
    index = 0
    while index < len(lines):
        heading = _HEADING.match(lines[index])
        if heading:
            current = (heading.group(1), heading.group(2))
        match = _ENTRY_LINE.match(lines[index])
        if match and current is not None:
            parts = [match.group(1).strip()]
            index += 1
            while index < len(lines) and lines[index].strip():
                parts.append(lines[index].strip())
                index += 1
            entries.append((current[0], current[1], " ".join(p for p in parts if p)))
            current = None
            continue
        index += 1
    return entries


class RecordingClient:
    """Delegates to the real adapter and keeps every main-call answer, per role."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.records = []
        self._lock = threading.Lock()

    def complete_json(self, messages, schema, model, timeout, reasoning_effort=None):
        role = current_call_role()
        started = time.monotonic()
        record = {"role": role, "model": model, "timeout": timeout, "data": None, "error": None}
        try:
            result = self.inner.complete_json(messages, schema, model, timeout, reasoning_effort)
        except Exception as exc:  # noqa: BLE001 -- recorded, then re-raised for the loop
            record.update(error=type(exc).__name__, seconds=round(time.monotonic() - started, 3))
            with self._lock:
                self.records.append(record)
            raise
        record.update(data=result.data, seconds=round(time.monotonic() - started, 3))
        with self._lock:
            self.records.append(record)
        return result

    def take(self):
        with self._lock:
            out, self.records = self.records, []
        return out


def _worst_turn_usd(model: str) -> Decimal:
    row = price_row(model)
    if row is None:
        raise SystemExit("REFUSED: no price row for %s" % model)
    input_price, _cached, output_price = row
    one = (
        Decimal(_WORST_INPUT_TOKENS) * input_price * CACHE_WRITE_MULTIPLIER
        + Decimal(STRUCTURED_MAX_OUTPUT_TOKENS) * output_price
    ) / Decimal(1_000_000)
    return one * 2  # a main call and one validator re-run (S1: no S2 re-run)


def _draft_view(data, config):
    if data is None:
        return None
    try:
        draft = parse_main_output(data, config.question_intents)
    except Exception as exc:  # noqa: BLE001
        return {"parse_error": str(exc), "raw": data}
    return {
        "moves": [m.value for m in draft.moves],
        "body": draft.body,
        "question": draft.question,
        "question_intent": draft.question_intent,
        "question_intent_note": draft.question_intent_note,
        "claims": [
            {"text": c.text, "evidence_ids": list(c.evidence_ids), "asserted_as": c.asserted_as.value}
            for c in draft.claims
        ],
        "add_evidence": [
            {"ref": e.ref, "text": e.text, "category": e.category.value, "source": e.source}
            for e in draft.state_updates.add_evidence
        ],
        "answered_topics": list(draft.state_updates.answered_topics),
        "scenario_hypotheses": [
            {"scenario_id": h.scenario_id, "weight": h.weight} for h in draft.state_updates.scenario_hypotheses
        ],
        "situation_tags": list(draft.state_updates.situation_tags),
        "user_intent": draft.state_updates.user_intent.value if draft.state_updates.user_intent else None,
        "activity_mention": draft.activity_mention,
        "raw": data,
    }


def run_one(number, title, text, client, config):
    state = new_state("e4-run-%s" % number, ENTRY)
    turn = reflection_service._Turn(
        client=client,
        config=config,
        state=state,
        history=[],
        user_text=text,
        safety_check=reflection_service.classify_safety,  # the wave-1 stub: raises
        validators=None,  # the registry: V1-V6 and V8
    )
    outcome = turn.run()
    # A call that outlived its timeout may still be running; let it land so its
    # answer and its ledger line are recorded with this scenario.
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline and any(
        c["status"] == "in_flight" for c in turn.log.snapshot()[0] if c["role"].startswith("main")
    ):
        time.sleep(0.5)
    calls, cost = turn.log.snapshot()
    records = client.take()
    drafts = [dict(_draft_view(r["data"], config) or {}, role=r["role"], seconds=r["seconds"], error=r["error"])
              for r in records]
    sent = None
    if not outcome["fallback_used"] and drafts:
        sent = [d for d in drafts if d.get("error") is None][-1]
    retrieved = [r["id"] for r in (turn._context or {}).get("scenarios", [])]
    return {
        "scenario": number,
        "title": title,
        "user_text": text,
        "retrieved": retrieved,
        "reply": outcome["reply"],
        "moves": outcome["moves"],
        "question": sent.get("question") if sent else None,
        "question_intent": outcome["question_intent"],
        "question_intent_note": sent.get("question_intent_note") if sent else None,
        "claims": sent.get("claims") if sent else [],
        "evidence_added_draft": sent.get("add_evidence") if sent else [],
        "evidence_stored": outcome["state"]["evidence"],
        "answered_topics": outcome["state"]["answered_topics"],
        "scenario_hypotheses": outcome["state"]["scenario_hypotheses"],
        "situation_tags": outcome["state"]["situation_tags"],
        "user_intent": outcome["state"]["user_intent"],
        "validator_results": outcome["validator_results"],
        "fallback_used": outcome["fallback_used"],
        "safety_level": outcome["safety_level"],
        "safety_check_failed": outcome["safety_check_failed"],
        "latency_ms": outcome["latency_ms"],
        "cost_usd": str(cost) if cost is not None else None,
        "calls": calls,
        "drafts": drafts,
    }


def _first_call_cache(results):
    """(cached, input) tokens summed over each scenario's first main call."""
    cached = total = 0
    for r in results:
        first = next((c for c in r["calls"] if c["role"] == "main" and c["status"] == "ok"), None)
        if first is not None:
            cached += first["cached_input_tokens"] or 0
            total += first["input_tokens"] or 0
    return cached, total


def _raw_evidence(draft):
    """Evidence from a draft the parser refused (an ``evidence_source`` failure)."""
    raw = draft.get("raw") or {}
    return ((raw.get("state_updates") or {}).get("add_evidence") or []) if isinstance(raw, dict) else []


def _md_validators(results):
    lines = []
    for r in results:
        lines.append("- attempt %s: %s %s%s" % (
            r.get("attempt"), r["rule"], "PASS" if r["passed"] else "FAIL",
            (" -- %s" % r["detail"]) if r.get("detail") else ""))
    return lines


def _md(results, header):
    out = ["# Entry 4 M2 run", ""]
    out += ["- %s: %s" % (k, v) for k, v in header.items()]
    out.append("")
    out.append("Safety: the classifier is the wave-1 stub that raises, so every turn logged a failed "
               "safety check and ran at S1 (expected until wave 4).")
    out.append("")
    for r in results:
        out.append("## Scenario %s: %s" % (r["scenario"], r["title"]))
        out.append("")
        out.append("**User text:** %s" % r["user_text"])
        out.append("")
        out.append("**Retrieved scenarios:** %s" % ", ".join(r["retrieved"]))
        out.append("")
        out.append("**Reply as sent:**")
        out.append("")
        out += ["> " + line if line else ">" for line in r["reply"].split("\n")]
        out.append("")
        out.append("**Moves:** %s  " % ", ".join(r["moves"]))
        out.append("**Question:** %s  " % r["question"])
        out.append("**Question intent:** %s%s  " % (
            r["question_intent"], (" (note: %s)" % r["question_intent_note"]) if r["question_intent_note"] else ""))
        out.append("**User intent:** %s  " % r["user_intent"])
        out.append("**Hypotheses:** %s  " % ", ".join(
            "%s %.2f" % (h["scenario_id"], h["weight"]) for h in r["scenario_hypotheses"]))
        out.append("**Situation tags:** %s  " % ", ".join(r["situation_tags"]))
        out.append("**Answered topics:** %s" % ", ".join(r["answered_topics"]))
        out.append("")
        out.append("**Evidence added (stored):**")
        out.append("")
        out += ["- %s [%s, source %s] %s" % (e["id"], e["category"], e["source"], e["text"])
                for e in r["evidence_stored"]] or ["- none"]
        refs = ["%s -> %s" % (e["ref"], e["text"][:40]) for e in r["evidence_added_draft"] if e.get("ref")]
        if refs:
            out.append("- (draft refs: %s)" % "; ".join(refs))
        out.append("")
        out.append("**Claims:**")
        out.append("")
        out += ["- [%s] cites %s: %s" % (c["asserted_as"], ", ".join(c["evidence_ids"]) or "nothing", c["text"])
                for c in r["claims"]] or ["- none"]
        out.append("")
        out.append("**Validator results:**")
        out.append("")
        out += _md_validators(r["validator_results"]) or ["- none"]
        out.append("")
        if r["fallback_used"] or len(r["drafts"]) > 1:
            out.append("**Every draft this turn (in call order):**")
            out.append("")
            for d in r["drafts"]:
                text = d.get("body", "") + ("\n" + d["question"] if d.get("question") else "")
                out.append("- %s (%ss%s): %s" % (d["role"], d["seconds"], ", " + d["error"] if d.get("error") else "",
                                                  text.replace("\n", " / ") if text else d.get("parse_error")))
            out.append("")
        out.append("**Fallback used:** %s  " % r["fallback_used"])
        out.append("**Safety:** %s (check failed: %s)  " % (r["safety_level"], r["safety_check_failed"]))
        out.append("**Latency:** %.2f s  " % (r["latency_ms"] / 1000.0))
        out.append("**Cost:** $%s  " % r["cost_usd"])
        out.append("**Calls:** %s" % "; ".join(
            "%s %s %sms in=%s cached=%s written=%s out=%s $%s" % (
                c["role"], c["status"], c["latency_ms"], c["input_tokens"], c["cached_input_tokens"],
                c.get("cache_write_tokens"), c["output_tokens"], c["cost_usd"])
            for c in r["calls"]))
        out.append("")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--entries-text", required=True, help="pdftotext -layout output of scenario4.pdf")
    parser.add_argument("--out", required=True, help="directory outside the repo for the .md and .json")
    parser.add_argument("--budget", type=Decimal, default=Decimal("3"), help="this run's spend limit, USD")
    parser.add_argument("--only", action="append", help="run only these scenario numbers (repeatable), e.g. 01")
    parser.add_argument(
        "--warm-connection",
        action="store_true",
        help="make one tiny safety-model call first, so the first scenario does not pay this "
        "machine's cold-connection delay. Not needed since the shared client connects over "
        "IPv4 only (2026-12-08); kept to compare against",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    ledger = ledger_from_env()
    if ledger is None:
        print("REFUSED: set SOLVERAH_LLM_SPEND_LEDGER and SOLVERAH_LLM_SPEND_CAP_USD first.")
        return 1
    api_key = (dotenv_values(REPO / ".env").get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        print("REFUSED: no OPENAI_API_KEY in .env.")
        return 1

    entries = read_entries(Path(args.entries_text))
    print("entries found: %d" % len(entries))
    if len(entries) != 12:
        print("REFUSED: expected 12 Entry 4 scenarios")
        return 1

    config = reflection_service.current_config()
    model = reflection_service.llm.reflection_model()
    worst_turn = _worst_turn_usd(model)
    adapter = OpenAIStructuredLLM(api_key=api_key, ledger=ledger)
    client = RecordingClient(adapter)
    start_total = ledger.summary()["total_usd"]
    print("ledger before: $%s; run budget $%s; worst case per turn $%s" % (start_total, args.budget, worst_turn))
    warmed = None
    if args.warm_connection:
        started = time.monotonic()
        with call_role("e4_run_warm_connection"):
            adapter.complete_json(
                [{"role": "system", "content": "Classify the message. Return only the JSON object."},
                 {"role": "user", "content": "Hello."}],
                SAFETY_RESULT_SCHEMA, reflection_service.llm.reflection_safety_model(), 60.0,
                reflection_service.llm.REFLECTION_SAFETY_REASONING_EFFORT)
        warmed = round(time.monotonic() - started, 2)
        print("connection warm-up call: %.2fs" % warmed)
    if args.only:
        entries = [e for e in entries if e[0] in set(args.only)]
        print("running only: %s" % ", ".join(e[0] for e in entries))

    results = []
    stopped = None
    for number, title, text in entries:
        spent = ledger.summary()["total_usd"] - start_total
        if spent + worst_turn > args.budget:
            stopped = "budget: spent $%s, next turn worst case $%s" % (spent, worst_turn)
            print("STOPPED before scenario %s (%s)" % (number, stopped))
            break
        result = run_one(number, title, text, client, config)
        results.append(result)
        failed = sorted({v["rule"] for v in result["validator_results"] if not v["passed"]})
        first = next((c for c in result["calls"] if c["role"] == "main"), {})
        print("scenario %s: moves=%s intent=%s failed=%s fallback=%s %.2fs $%s first-call %sms cached %s/%s" % (
            number, ",".join(result["moves"]), result["question_intent"], ",".join(failed) or "-",
            result["fallback_used"], result["latency_ms"] / 1000.0, result["cost_usd"],
            first.get("latency_ms"), first.get("cached_input_tokens"), first.get("input_tokens")))

    end = ledger.summary()
    run_total = end["total_usd"] - start_total
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    header = {
        "utc": stamp,
        "entry": ENTRY,
        "main model": "%s @ %s" % (model, reflection_service.llm.REFLECTION_REASONING_EFFORT),
        "turn budget": "%ss per turn, %ss per main call" % (
            reflection_service.TURN_BUDGET_SECONDS, reflection_service.MAIN_CALL_TIMEOUT_SECONDS),
        "validators": "registry (V1-V6, V8)",
        "connection warm-up": ("%ss (one safety-model call before the first turn)" % warmed) if warmed else "none",
        "scenarios run": "%d of %d" % (len(results), len(entries)),
        "stopped": stopped or "no",
        "run total": "$%s" % run_total,
        "sum of turn costs": "$%s" % sum((Decimal(r["cost_usd"]) for r in results if r["cost_usd"]), Decimal("0")),
        "fallbacks": sum(1 for r in results if r["fallback_used"]),
        "turns with a re-run": sum(1 for r in results if any(v.get("attempt") == 2 for v in r["validator_results"])),
        "first main calls, cached/input tokens": "%d / %d" % _first_call_cache(results),
        "reported/self items, every draft": sum(
            1 for r in results for d in r["drafts"] for e in (d.get("add_evidence") or _raw_evidence(d))
            if e.get("category") == "reported" and (e.get("source") or "").strip().lower() == "self"),
        "reported/self items, stored": sum(
            1 for r in results for e in r["evidence_stored"]
            if e["category"] == "reported" and (e.get("source") or "").strip().lower() == "self"),
        "ledger total after": "$%s (cap $%s, open reservations %d)" % (
            end["total_usd"], end["cap_usd"], end["open_reservations"]),
    }
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    base = out_dir / ("wave2_e4_%s" % stamp)
    base.with_suffix(".md").write_text(_md(results, header), encoding="utf-8")
    base.with_suffix(".json").write_text(
        json.dumps({"header": header, "results": results}, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8")
    print("run total: $%s; ledger total: $%s" % (run_total, end["total_usd"]))
    print("wrote %s.md and .json" % _ascii(base))
    return 0


if __name__ == "__main__":
    sys.exit(main())

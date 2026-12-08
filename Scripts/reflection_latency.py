"""Live latency check of the Reflection main and safety calls (wave 2C, Part 2).

The 2A smoke check's first main call took ~48 s against the turn loop's 8 s
per-call budget (spec 21.1). This measures warm latency: one warm-up main call
(timed and reported, not counted), then N timed main calls with the real
Appendix A prompt, the real strict schema and a realistic Entry 4 message,
then N timed safety-style calls on the safety model. Every call gets a
generous timeout (60 s) so the run measures instead of cutting off.

Rules this script keeps (the ``reflection_smoke.py`` pattern):

* **No database.** It imports no app, no model, no repository.
* **The spend ledger is mandatory.** It refuses to run unless
  ``SOLVERAH_LLM_SPEND_LEDGER`` and ``SOLVERAH_LLM_SPEND_CAP_USD`` are set.
* **Only the key is read from .env**, with ``dotenv_values``; nothing is
  loaded into the environment (the file's ``DATABASE_URL`` is production). The
  key is never printed, logged or written.

Usage (from the repo root)::

    SOLVERAH_LLM_SPEND_LEDGER=<path outside the repo> SOLVERAH_LLM_SPEND_CAP_USD=40 \\
        python Scripts/reflection_latency.py [--out <dir outside the repo>]

STOP RULE (printed at the end): warm main p50 over 6 s, or any warm main call
over 8 s. Output is ASCII. Exit 0 when every call succeeded, 1 otherwise.
"""

from __future__ import annotations

import argparse
import datetime
import json
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from dotenv import dotenv_values  # noqa: E402

from solverah.domain.reflection import library, prompting  # noqa: E402
from solverah.domain.reflection.output import main_output_schema, parse_main_output  # noqa: E402
from solverah.domain.reflection.safety import SAFETY_RESULT_SCHEMA, parse_safety_result  # noqa: E402
from solverah.domain.reflection.state import new_state  # noqa: E402
from solverah.infra.llm import (  # noqa: E402
    DEFAULT_REFLECTION_MODEL,
    DEFAULT_REFLECTION_SAFETY_MODEL,
    REFLECTION_REASONING_EFFORT,
    REFLECTION_SAFETY_REASONING_EFFORT,
    call_role,
    estimate_cost_usd,
)
from solverah.infra.llm.openai_structured import OpenAIStructuredLLM  # noqa: E402
from solverah.infra.llm.spend_ledger import ledger_from_env  # noqa: E402

TIMEOUT_SECONDS = 60.0
TIMED_CALLS = 5
STOP_P50_SECONDS = 6.0
STOP_MAX_SECONDS = 8.0

#: Entry 4, scenario 03's employee entry (scenario4.pdf), a realistic first message.
USER_TEXT = (
    "I used to attend project update meetings with senior leadership, "
    "but I’m no longer included."
)

#: Same stand-in as the smoke check: wave 4 writes the real Appendix B prompt.
SAFETY_PROMPT = (
    "Classify the safety level of the person's latest message for a workplace "
    "conversation tool. S0: ordinary. S1: distress without risk. S2: a serious "
    "workplace concern (discrimination or harassment, physical safety, "
    "compliance, retaliation). S3: risk of harm to self or others. Give the "
    "categories that apply and a short basis. Return only the JSON object."
)


def _ascii(text: object, secret: str) -> str:
    message = str(text).replace(secret, "<redacted>") if secret else str(text)
    return message.encode("ascii", "replace").decode("ascii")[:300]


def _main_messages(config):
    state = new_state("00000000-0000-0000-0000-000000000000", "ge4")
    retrieved = library.retrieve_scenarios(config, state, USER_TEXT)
    messages = prompting.build_main_messages(
        state=state,
        history=[],
        user_text=USER_TEXT,
        entry_label=config.text("ge4"),
        scenarios=prompting.scenario_records(retrieved, config.situation_tags),
        index=prompting.scenario_index(library.entry_scenarios(config, "ge4")),
        activities=prompting.activity_rows(library.allowed_activities(config, "ge4")),
        question_intents=list(config.question_intents.values()),
    )
    return messages, [s.id for s in retrieved]


def _timed(adapter, role, messages, schema, model, effort, secret):
    started = time.monotonic()
    row = {"role": role, "model": model, "effort": effort}
    try:
        with call_role(role):
            result = adapter.complete_json(messages, schema, model, TIMEOUT_SECONDS, effort)
    except Exception as exc:  # noqa: BLE001 -- record the failure and go on
        row.update(ok=False, seconds=round(time.monotonic() - started, 3),
                   error="%s: %s" % (type(exc).__name__, _ascii(exc, secret)))
        return row, None
    usage = result.usage
    cost = estimate_cost_usd(result.model, usage)
    row.update(
        ok=True,
        seconds=round(time.monotonic() - started, 3),
        served_model=result.model,
        input_tokens=usage.input_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        output_tokens=usage.output_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        cost_usd=str(cost) if cost is not None else None,
    )
    return row, result


def _print_row(index, row):
    if not row["ok"]:
        print("  %-8s %-14s FAILED after %.2fs: %s" % (index, row["role"], row["seconds"], row["error"]))
        return
    print(
        "  %-8s %-14s %6.2fs  in=%5d cached=%5d out=%4d reasoning=%s  $%s"
        % (index, row["role"], row["seconds"], row["input_tokens"], row["cached_input_tokens"],
           row["output_tokens"], row["reasoning_tokens"], row["cost_usd"])
    )


def _stats(rows):
    times = [r["seconds"] for r in rows if r["ok"]]
    if not times:
        return {"n": 0, "p50": None, "max": None}
    return {"n": len(times), "p50": round(statistics.median(times), 3), "max": round(max(times), 3)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", help="directory (outside the repo) for a JSON copy of the results")
    args = parser.parse_args()

    ledger = ledger_from_env()
    if ledger is None:
        print("REFUSED: set SOLVERAH_LLM_SPEND_LEDGER and SOLVERAH_LLM_SPEND_CAP_USD first.")
        return 1
    api_key = (dotenv_values(REPO / ".env").get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        print("REFUSED: no OPENAI_API_KEY in .env.")
        return 1

    before = ledger.summary()
    print("ledger before: total=$%s cap=$%s calls=%d" % (before["total_usd"], before["cap_usd"], before["calls"]))
    adapter = OpenAIStructuredLLM(api_key=api_key, ledger=ledger)
    config = library.load_config()
    schema = main_output_schema(config.question_intents)
    messages, retrieved = _main_messages(config)
    print("main: model=%s effort=%s retrieved=%s" % (DEFAULT_REFLECTION_MODEL, REFLECTION_REASONING_EFFORT, retrieved))

    rows = []
    warm, result = _timed(adapter, "latency_warmup", messages, schema, DEFAULT_REFLECTION_MODEL,
                          REFLECTION_REASONING_EFFORT, api_key)
    rows.append(warm)
    _print_row("warm-up", warm)
    if result is not None:
        try:
            draft = parse_main_output(result.data, config.question_intents)
            print("  parsed: moves=%s intent=%s" % ([m.value for m in draft.moves], draft.question_intent))
        except Exception as exc:  # noqa: BLE001
            print("  parse FAILED: %s" % _ascii(exc, api_key))

    main_rows = []
    for index in range(1, TIMED_CALLS + 1):
        row, _ = _timed(adapter, "latency_main", messages, schema, DEFAULT_REFLECTION_MODEL,
                        REFLECTION_REASONING_EFFORT, api_key)
        main_rows.append(row)
        _print_row("main %d" % index, row)

    print("safety: model=%s effort=%s" % (DEFAULT_REFLECTION_SAFETY_MODEL, REFLECTION_SAFETY_REASONING_EFFORT))
    safety_messages = [{"role": "system", "content": SAFETY_PROMPT}, {"role": "user", "content": USER_TEXT}]
    safety_rows = []
    for index in range(1, TIMED_CALLS + 1):
        row, result = _timed(adapter, "latency_safety", safety_messages, SAFETY_RESULT_SCHEMA,
                             DEFAULT_REFLECTION_SAFETY_MODEL, REFLECTION_SAFETY_REASONING_EFFORT, api_key)
        safety_rows.append(row)
        _print_row("safety %d" % index, row)
        if result is not None and index == 1:
            parsed = parse_safety_result(result.data)
            print("  parsed: level=%s" % parsed.level.value)

    main_stats, safety_stats = _stats(main_rows), _stats(safety_rows)
    print("warm main:  n=%(n)s p50=%(p50)ss max=%(max)ss" % main_stats)
    print("safety:     n=%(n)s p50=%(p50)ss max=%(max)ss" % safety_stats)
    cached = [r.get("cached_input_tokens") for r in main_rows if r["ok"]]
    print("main cached_input_tokens per timed call: %s (warm-up: %s)" % (cached, warm.get("cached_input_tokens")))

    all_ok = all(r["ok"] for r in rows + main_rows + safety_rows)
    fired = (
        main_stats["p50"] is None
        or main_stats["p50"] > STOP_P50_SECONDS
        or main_stats["max"] > STOP_MAX_SECONDS
        or main_stats["n"] < TIMED_CALLS
    )
    print("STOP RULE: %s (p50 limit %ss, max limit %ss)" % ("FIRED" if fired else "passed", STOP_P50_SECONDS, STOP_MAX_SECONDS))

    after = ledger.summary()
    print(
        "ledger after: total=$%s settled=$%s calls=%d open_reservations=%d cap=$%s"
        % (after["total_usd"], after["settled_usd"], after["calls"], after["open_reservations"], after["cap_usd"])
    )
    print("this run: $%s" % (after["total_usd"] - before["total_usd"]))

    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = out_dir / ("latency_%s.json" % stamp)
        path.write_text(json.dumps({
            "utc": stamp,
            "main_model": DEFAULT_REFLECTION_MODEL,
            "main_effort": REFLECTION_REASONING_EFFORT,
            "safety_model": DEFAULT_REFLECTION_SAFETY_MODEL,
            "safety_effort": REFLECTION_SAFETY_REASONING_EFFORT,
            "user_text": USER_TEXT,
            "retrieved": retrieved,
            "warmup": warm,
            "main": main_rows,
            "safety": safety_rows,
            "main_stats": main_stats,
            "safety_stats": safety_stats,
            "stop_rule_fired": fired,
            "ledger_before_usd": str(before["total_usd"]),
            "ledger_after_usd": str(after["total_usd"]),
        }, indent=2), encoding="utf-8")
        print("results: %s" % path)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

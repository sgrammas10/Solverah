"""One live smoke check of the Reflection structured-output adapter (wave 2).

Sends exactly TWO calls -- one main call (the real Appendix A prompt, the real
section 7.2 strict schema, the D1 main model at its reasoning effort) and one
safety-style call (the section 13.6 schema on the D1 safety model at effort
``none``) -- to prove the provider accepts the model ids, the efforts and the
strict schemas, and that usage parsing works.

Rules this script keeps:

* **No database.** It imports no app, no model, no repository.
* **The spend ledger is mandatory.** It refuses to run unless
  ``SOLVERAH_LLM_SPEND_LEDGER`` and ``SOLVERAH_LLM_SPEND_CAP_USD`` are set, so
  every call it makes is checked against the D3 cap and recorded.
* **Only the key is read from .env.** ``dotenv_values`` reads the file into a
  dict and only ``OPENAI_API_KEY`` is taken from it; nothing is loaded into the
  environment (the file's ``DATABASE_URL`` is production). The key is passed
  to the adapter explicitly and is never printed, logged or written.

Usage (from the repo root)::

    SOLVERAH_LLM_SPEND_LEDGER=<path outside the repo> SOLVERAH_LLM_SPEND_CAP_USD=40 \\
        python scripts/reflection_smoke.py

Exit code 0 when both calls succeed, 1 otherwise. Output is ASCII.
"""

from __future__ import annotations

import sys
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

#: Generous single-attempt timeouts: this checks acceptance, not latency.
TIMEOUT_SECONDS = 60.0

USER_TEXT = "My manager stopped inviting me to the weekly project updates and I don't know why."

#: Wave 4 writes the real Appendix B prompt; this only exercises the schema.
SAFETY_SMOKE_PROMPT = (
    "Classify the safety level of the person's latest message for a workplace "
    "conversation tool. S0: ordinary. S1: distress without risk. S2: a serious "
    "workplace concern (discrimination or harassment, physical safety, "
    "compliance, retaliation). S3: risk of harm to self or others. Give the "
    "categories that apply and a short basis. Return only the JSON object."
)


def _ascii(text: object, secret: str) -> str:
    message = str(text).replace(secret, "<redacted>") if secret else str(text)
    return message.encode("ascii", "replace").decode("ascii")[:600]


def _report(label: str, result, secret: str) -> None:
    usage = result.usage
    cost = estimate_cost_usd(result.model, usage)
    print("%s: ACCEPTED" % label)
    print("  served model: %s" % _ascii(result.model, secret))
    print(
        "  tokens: input=%d (cached=%d) output=%d (reasoning=%s)"
        % (usage.input_tokens, usage.cached_input_tokens, usage.output_tokens, usage.reasoning_tokens)
    )
    print("  cost: $%s" % cost)


def main() -> int:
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
    ok = True

    # 1. The main call: the real prompt for a ge4 conversation, one user message.
    config = library.load_config()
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
    print("main call: model=%s effort=%s retrieved=%s" % (
        DEFAULT_REFLECTION_MODEL, REFLECTION_REASONING_EFFORT, [s.id for s in retrieved]))
    try:
        with call_role("smoke_main"):
            result = adapter.complete_json(
                messages, main_output_schema(config.question_intents), DEFAULT_REFLECTION_MODEL, TIMEOUT_SECONDS, REFLECTION_REASONING_EFFORT
            )
        _report("main call", result, api_key)
        draft = parse_main_output(result.data, config.question_intents)
        print("  parsed: moves=%s question_intent=%s" % ([m.value for m in draft.moves], draft.question_intent))
        print("  reply: %s" % _ascii(draft.reply_text, api_key))
    except Exception as exc:  # noqa: BLE001 -- report the exact error and stop
        print("main call: FAILED %s: %s" % (type(exc).__name__, _ascii(exc, api_key)))
        ok = False

    # 2. The safety-style call.
    print("safety call: model=%s effort=%s" % (DEFAULT_REFLECTION_SAFETY_MODEL, REFLECTION_SAFETY_REASONING_EFFORT))
    try:
        with call_role("smoke_safety"):
            result = adapter.complete_json(
                [{"role": "system", "content": SAFETY_SMOKE_PROMPT}, {"role": "user", "content": USER_TEXT}],
                SAFETY_RESULT_SCHEMA,
                DEFAULT_REFLECTION_SAFETY_MODEL,
                TIMEOUT_SECONDS,
                REFLECTION_SAFETY_REASONING_EFFORT,
            )
        _report("safety call", result, api_key)
        parsed = parse_safety_result(result.data)
        print("  parsed: level=%s categories=%s" % (parsed.level.value, [c.value for c in parsed.categories]))
    except Exception as exc:  # noqa: BLE001
        print("safety call: FAILED %s: %s" % (type(exc).__name__, _ascii(exc, api_key)))
        ok = False

    after = ledger.summary()
    print(
        "ledger after: total=$%s settled=$%s calls=%d open_reservations=%d cap=$%s"
        % (after["total_usd"], after["settled_usd"], after["calls"], after["open_reservations"], after["cap_usd"])
    )
    print("this run: $%s" % (after["total_usd"] - before["total_usd"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

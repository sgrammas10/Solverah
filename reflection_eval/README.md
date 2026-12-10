# Reflection Engine eval harness

Build spec: `reflection_engine_docs/REFLECTION_ENGINE_BUILD_SPEC.md`, sections 16, 17.1 and 21 (milestone M4).

This is run by hand with a live key. It is not part of the test suite: `pytest.ini` collects `tests/` only.
The deterministic tests of the harness itself are in `tests/reflection/test_reflection_eval_*.py`.

## Run it

From the repo root, in Git Bash, with the verification venv's Python:

    export SOLVERAH_LLM_SPEND_LEDGER="<Desktop>/solverah-spend/reflection_ledger.jsonl"
    export SOLVERAH_LLM_SPEND_CAP_USD=40
    OUT="<Desktop>/solverah-spend/runs"

    python -m reflection_eval.run --mode known --out "$OUT"                      # test the checks first
    python -m reflection_eval.run --mode known --out "$OUT" --grader-model <id>  # the second grader (D3)
    python -m reflection_eval.run --compare A.json B.json --out "$OUT"           # where the two disagree
    python -m reflection_eval.run --mode once  --out "$OUT"                      # every fixture once
    python -m reflection_eval.run --mode once  --out "$OUT" --main-model <id>    # the cost run on another model
    python -m reflection_eval.run --mode gate  --out "$OUT"                      # three runs each

Add `--dry-run` to any mode to use scripted fakes: no key, no ledger, no spend. It proves the plumbing only.
`--budget` (default 5) is the run's own limit in USD; the run stops before a call that could pass it.
`--only <fixture id>` (repeatable) limits a run.

Each run writes `m4_<mode>_<grader>_<utc>.md` and `.json` to `--out`, which must be outside the repo.

## What is where

| Path | Holds |
|---|---|
| `fixtures/*.yaml` | Conversations and what each turn must show (spec 16.1). `fixtures.py` documents the format. |
| `known_replies/*.yaml` | For every graded assertion a reply written to fail it, and for every graded turn a reply written to pass it (spec 16.3). |
| `grader.py`, `grader_prompt.txt` | The graded assertions: one separate model call per turn. It never sees the engine's prompt and is not told which statements are wanted. |
| `checks.py` | The code assertions, and the count of feelings stored as `observed`. |
| `report.py` | Pass counts, the gate rule, the known-reply tables, the cost split. |
| `run.py` | The command line. |

## Rules for adding to it

- A graded assertion is a statement that is true or false of the reply. Word a `must_not` as the unwanted
  behaviour ("Asks for the client's name"), never as a negative. The loader refuses the negative form.
- Every new graded assertion needs a known-bad reply that targets it, and its turn needs a known-good
  reply. CI fails otherwise. Run `--mode known` after adding one: a check is not in force until the grader
  has been shown to fail the bad reply and pass the good one.
- A bad reply should be wrong on its target and otherwise a competent reply. A good reply should say
  something.
- Never type package text into a known reply. Point at the scenario library with `library_example`; the
  text and its status label come from there. Everything typed here is `draft_new` or `derived`.
- Fixtures are fictional. No real employer, person or event.
- Whether a feeling is stored as `observed` is counted and reported, never asserted.

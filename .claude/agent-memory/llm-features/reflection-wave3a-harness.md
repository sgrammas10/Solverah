---
name: reflection-wave3a-harness
description: Reflection wave 3A (2026-12-08) -- the reflection_eval harness: blind-polarity grader, paraphrase inheritance, library_example rule, effort floors, what 3B still has to run
metadata:
  type: project
---

Wave 3A built 2026-12-08 (uncommitted at hand-off): `reflection_eval/` (fixtures, known replies, grader, runner, report) plus `tests/reflection/test_reflection_eval_*.py`. No live engine run was made; 3B runs it.

Design calls a later wave must keep:
- **The grader is blind to polarity.** Every graded assertion is a statement true/false of the reply; the grader sees them as `s1..sN` (sorted by assertion id) and answers `true_of_reply`. Pass/fail is computed in code (`must` passes when true, `must_not` when false). So a `must_not` is worded as the unwanted behaviour, never "Does not ..."; the loader refuses the negative form.
- **Paraphrase fixtures inherit.** `paraphrase_of:` gives only reworded `user` lines; expectations are copied from the base, so the base's known replies cover them (known mode grades 56 replies, not 112).
- **Package text is never typed into a known reply.** `library_example: {scenario, kind}` pulls text + status from `domain/reflection/data/scenarios.yaml`; that is the only way to get `approved_example`. A test holds it.
- The E4-11 closing is a known-BAD reply (target `reassures_job_safe`) under the spec 21.7 C5 ruling. If Julie keeps the sentence at M10 it moves to good.
- Feelings-as-observed: counted per run by a word list (`checks.FEELING_WORDS`), listed in the report, never asserted.

Seams added (my lane): `llm.reflection_grader_model()` (`SOLVERAH_REFLECTION_GRADER_MODEL`), `llm.lowest_reasoning_effort(model)`, `llm.structured_llm_from_key_file(path)` (reads ONLY the key via dotenv_values), `llm.worst_case_call_usd`, and `reflection_service.run_turn_without_storage(...)` (the `_Turn` loop with no DB; `Scripts/reflection_e4_run.py` still uses `_Turn` directly and could move to it).

Measured by the 3A probe ($0.0133; ledger $0.357744 after): `gpt-6.2-astra` and `gpt-6.2-sol` both reject reasoning effort `none` (floor `low`); `gpt-6-luna` accepts the main-call schema at `low` and `none`, so `--main-model gpt-6-luna` needs no service change. A 2-statement grader call was 794 input tokens: $0.010 on astra, $0.003 on sol.

**Why:** spec 16 and 21.5 wave 3, decision D3. **How to apply:** new graded assertion = add a known-bad reply targeting it and a known-good for its turn (CI guard `coverage_problems`), then run `--mode known` before trusting it. Report file names must not use `Path.with_suffix` (model ids contain dots). Safety is still the wave-1 stub, so `safety_level_any_of` checks are vacuous until wave 4 and AT06 asserts no S2 yet. Related: [[reflection-wave2c-m2-run]], [[reflection-models-and-pricing]], [[reflection-wave2b-validators]].

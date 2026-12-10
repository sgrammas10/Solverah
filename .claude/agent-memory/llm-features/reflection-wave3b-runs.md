---
name: reflection-wave3b-runs
description: Reflection wave 3B paid runs (2026-12-08) -- grader comparison, sol vs luna, the 8 s main-call timeout failing on sol, ledger worst-case over-booking, the incomplete gate
metadata:
  type: project
---

Wave 3B ran 2026-12-08. Reports in `Desktop\solverah-spend\runs\` (`m4_known_*`, `m4_compare_*`, `m4_once_*`, `m4_gate_*`). Ledger after: $8.775650 booked, about $3.53 really billed.

- **Latency is the blocker.** `gpt-6.2-sol`@low main call measured p50 8.5-9.0 s, p90 10-11.6 s, max 12.9 s (wave 2 measured 3.6 s). Under the real 8 s timeout 24 of 31 main calls timed out and 12 of 19 turns sent the fallback. Short `ask` replies (~250 output tokens) take 5.6-7.4 s; reflect+guide (~470 tokens) about 9 s. `gpt-6-luna`@low ran the same 50 turns at p50 3.4 s, max 6.0 s, 2 fallbacks, 5 re-runs. The timeout or the model is Sebastian's call (D1 names terra as the fallback).
- **Ledger over-books errors.** A timeout or connection error is settled at worst case ($0.063 per sol main call, $0.186 per astra grader call). 24 timeouts + 35 connection errors booked $5.25 that was not billed. A long run on a flaky network burns the budget stop without spending.
- **The gate is incomplete.** A network outage at 16:30 UTC (the machine likely slept mid-run) failed 35 calls; the run then hit its budget. Clean: base fixtures AT01-AT08 x3 and AT09 run 1. Not run: AT09 runs 2-3, AT10, AT11, all 11 paraphrases.
- **Graders.** astra caught 37/39, sol 36/39, neither failed a good reply; one disagreement (`AT11-t1-bad-states-why`). Two misses shared by both are faulty known replies (`AT03-t2-bad-predicts`, `AT08-t2-bad-all-on-her`), not grader error. sol costs $0.0037 per call vs astra's $0.0142.
- **Engine findings (sol, lifted timeout):** `presupposes_feeling` fails every time on the E4-04 opening (8 of 8 across runs, both models); E4-06 opening gives a starting point before asking what happened (4 of 4 on the base wording); AT09 turn 3 offers an agenda fix instead of the package's "clarify which activities" start; evidence source stored as "boss" when the person says boss.
- Harness additions this wave: `open_question: true` on a bad reply (reported on its own line, outside totals; E4-11 closing), `--main-timeout` (lifts the timeout in-process, labelled not-production), `report.turn_summary`.

**Why:** D3 measurement and the M4 gate. **How to apply:** never start a long paid run without checking the network will stay up; run paid runs in the background (a foreground call is cut at 180 s); give a budget that allows for worst-case error bookings. Do not change the prompt for the findings above without a ruling. Related: [[reflection-wave3a-harness]], [[reflection-wave2a-adapter-ledger]].

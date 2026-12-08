---
name: reflection-wave2c-m2-run
description: Paid Entry 4 runs (2C and the 2026-12-08 fix re-run) -- transcript paths, spend, what the fixes changed, and the threads still open
metadata:
  type: project
---

Paid M2 runs, 12 Entry 4 openings through `_Turn` with the default validators, `Scripts/reflection_e4_run.py`. Transcripts OUTSIDE the repo in `Desktop\solverah-spend\runs\`:
- 2C: `wave2_e4_20261208T042715Z.{md,json}` ($0.140, 3 re-runs, 1 fallback from the cold IPv6 connect, 5 reported/self items, 0 cross-scenario cache hits).
- Fix re-run 2026-12-08: `wave2_e4_20261208T044642Z.{md,json}` ($0.083, 1 re-run, 0 fallbacks, 0 reported/self, first calls cached 3168/~4300, fresh process with no warm-up). Ledger $0.263 after.

Fixed 2026-12-08 (orchestrator rulings): V3 amended (attributed may cite observed/reported/unverified/interpretation/concern/unconfirmed_commitment); `reported` with source `self` is an `OutputInvalid` with rule id `evidence_source`; prompt says the person's own account is never reported; IPv4 client; cache breakpoints ([[reflection-prompt-caching]]).

Fixed 2026-12-08 (third fix, run `wave2_e4_20261208T045211Z`, $0.081, 0 re-runs, 0 fallbacks, ledger $0.344): prompt claims bullet matches amended V3; `reported` with null/empty source fails evidence_source; state merge stores `unknown` with source None. Scenario 06 now sends the full reflect+guide reply with two attributed claims.

Was open before that fix (now closed):
- The prompt's claims bullet still says "attributed (what someone told them)"; in scenario 06 the model marked "You know you need to report... you're nervous" as `fact` citing interpretation/concern, V3 failed it correctly, and the re-run dropped the acknowledgement. The bullet likely needs to match the amended V3 definition -- needs a ruling.
- `unknown` items get source `self` (6.2: unknown has no source); feelings ("I'm frustrated") stored as `observed`.

**How to apply:** read before the M4 harness/grader work; a prompt change needs a ruling first.

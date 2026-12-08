---
name: reflection-models-and-pricing
description: D1/D3 decisions 2026-12-07 -- Reflection model ids, reasoning efforts, env overrides, and the per-call price table with its token conventions
metadata:
  type: project
---

D1 (Sebastian, 2026-12-07): Reflection main call `gpt-6.2-sol` at reasoning effort `low` (API rejects `none` for it); safety call `gpt-6-luna` at `none`. Overrides `SOLVERAH_REFLECTION_MODEL`, `SOLVERAH_REFLECTION_SAFETY_MODEL` (read per call). Constants in `solverah/infra/llm/structured.py`.

D3 (Sebastian, 2026-12-07): every Reflection model call logs usage + estimated USD from M1 on. Price table `solverah/infra/llm/pricing.py`, USD/1M (input/cached/output), read from developers.openai.com/api/docs/pricing 2026-12-07: sol 2.00/0.10/10.00, luna 0.10/0.01/0.50, astra 8.00/0.40/40.00, terra 1.00/0.05/5.00. Since 2026-12-08 cache-write tokens (a third, disjoint input subset) bill at 1.25x input (`CACHE_WRITE_MULTIPLIER`), see [[reflection-prompt-caching]].

**Why:** live eval runs (wave 3+) need a measured cost per run before M6; the turn log is where it comes from.

**How to apply:** `Usage` conventions -- `input_tokens` includes cached (cached billed at cached rate, not twice); `output_tokens` includes reasoning (billed as output). A real adapter must convert to these. Unknown model -> cost None + WARNING, never a crash; a turn's `cost_usd` is None if any completed call is unpriced. A new model needs a price row and is a cost decision for Sebastian first. Related: [[reflection-engine-wave1]].

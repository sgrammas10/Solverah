---
name: reflection-prompt-caching
description: Why the Reflection main call cached 0 across conversations (GPT-6.2 lookup boundaries) and the explicit-breakpoint fix of 2026-12-08, with the cache-write price premium
metadata:
  type: project
---

On GPT-5.6+ models (our `gpt-6.2-sol`) a prompt-cache lookup happens ONLY at boundaries: explicit breakpoints, the implicit one (end of latest user message), earlier message endings, and the end of the initial run of developer messages. Consecutive leading system messages are NOT individually boundaries. The Reflection prompt opened with 4 system blocks, so two conversations sharing ~3,000 identical leading tokens cached 0; only re-runs (whole prior prompt as prefix) hit. Measured 2C run: 0 cached on every cross-scenario first call.

Fix (2026-12-08): `prompting.build_main_messages` marks `"cache_breakpoint": True` on REFERENCE (intents only, every entry), ENTRY (label + index + activities) and SCENARIO RECORDS (+ first_text); the adapter renders those as `input_text` blocks with `prompt_cache_breakpoint: {"mode": "explicit"}` (system role accepted by the API). Implicit mode stays on. Result: first calls cached 3168 of ~4,300 (68% overall, 74% after the first scenario), run cost $0.140 -> $0.083.

Cache WRITES cost 1.25x input (30m TTL); reads 0.05x on sol. `Usage.cache_write_tokens` + `pricing.CACHE_WRITE_MULTIPLIER` added the same day; every ledger line before 2026-12-08 priced writes at 1.0x (under-counted by up to ~$0.002 per uncached main call). `prompt_cache_key` no longer routes on these models (kept as an accounting label).

**Why:** orchestrator fix 3 after the wave 2C E4 run. **How to apply:** anything that varies per entry must stay out of the first two blocks; per-conversation material out of the first three; check `cache_write_tokens` in usage when estimating cost. Docs: developers.openai.com/api/docs/guides/prompt-caching. Related: [[reflection-wave2a-adapter-ledger]], [[reflection-models-and-pricing]].

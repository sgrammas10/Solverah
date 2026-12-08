---
name: reflection-wave2a-adapter-ledger
description: Reflection wave 2A (2026-12-07) -- OpenAI Responses adapter, D3 spend ledger location/format, IPv4-only shared client (2026-12-08), measured latency
metadata:
  type: project
---

Wave 2A built 2026-12-07. Adapter `solverah/infra/llm/openai_structured.py` uses the **Responses API** (strict `text.format` json_schema, `reasoning.effort`, `store=False`, `prompt_cache_key` = schema-hash name, `max_output_tokens` 4096 ASSUMPTION). One shared SDK client, `max_retries=0`. `get_structured_llm()` is the ONLY raiser of `LLMProviderUnavailable` (no key / no SDK / ledger path set without a valid cap).

D3 ledger: `solverah/infra/llm/spend_ledger.py`, on with `SOLVERAH_LLM_SPEND_LEDGER` + `SOLVERAH_LLM_SPEND_CAP_USD` (cap $40 through M4). File: `C:\Users\Sebastian Grammas\Desktop\solverah-spend\reflection_ledger.jsonl` (+ `.lock`). Lines: `reserve` then `call`. Total = settled + open reservations ($0.263 on 2026-12-08). Worst case now prices all input at the cache-write rate (1.25x). Live scripts (`Scripts/reflection_smoke.py`, `reflection_latency.py`, `reflection_e4_run.py`): key via `dotenv_values(".env")` only, never `load_dotenv`.

**IPv4 (built 2026-12-08):** on this machine both IPv6 addresses of api.openai.com time out on TCP connect (~21 s each), so every fresh process paid 20-48 s on its first call. The shared client is now `DefaultHttpxClient(transport=httpx2.HTTPTransport(local_address="0.0.0.0"))` (the SDK is on httpx2, not httpx). Proven: cold fresh-process first main call 5.6 s, no warm-up. `--warm-connection` is no longer needed.

Warm `gpt-6.2-sol`@low main call p50 ~3.6-4.0 s; `gpt-6-luna`@none p50 0.72 s.

**Why:** D1/D3 decisions; 21.1 latency budget is 8 s/main call. **How to apply:** the explicit transport means env proxy vars are ignored -- if a proxy is ever needed, add it to the transport. Related: [[reflection-models-and-pricing]], [[reflection-prompt-caching]], [[reflection-wave2c-m2-run]].

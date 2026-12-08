---
name: review-reflection-wave2
description: Reflection Engine wave-2 review (2026-12-07): adapter, D3 spend ledger, load caps approved for commit; per-user in-flight guard and httpx2 log pinning open before flag-on
metadata:
  type: project
---

Reviewed llm-features' wave 2 (uncommitted at the time) and approved it for commit with the flag off.
Cluster: 585 passed, 2 skipped (both in test_layering, both documented). Lane DB solverah_platform.

**Verified, so don't re-check:**
- The adapter never retries (`max_retries=0`, transport retries 0) and sends `store=False`. It logs nothing.
  openai 3.6.0 no longer logs request bodies, and the `openai` logger is pinned at WARNING.
- `LLMProviderUnavailable` is raised only in `get_structured_llm`. No client is built at import, so it is fork-safe.
- The IPv4 `DefaultHttpxClient(transport=...)` keeps the SDK timeout. It DROPS the SDK pool limits
  (falls back to httpx2's 100/20, harmless for a 32-thread pool) and ignores proxy env vars.
- Ledger: off when the path is unset. Reserve and settle happen under a lock. A crashed process over-counts, never under-counts.
- Caps release their slot on every path (try/finally). The daily count uses timestamptz and an aware UTC midnight.

**Open before flag-on:**
- Per-user in-flight guard. One user can hold all 3 slots, and 409 losers spend money without counting toward the daily cap.
- My lane: add `httpx2` and `httpcore2` to `_THIRD_PARTY_NOISE` in observability/logging.py.
  Both SDKs moved to httpx2, and httpx2 logs one INFO line per call.
- A test tying `_POOL_WORKERS`, `DEFAULT_MAX_CONCURRENT_TURNS`, and gunicorn `threads` together.
  Also clamp the env override. This is the wave-1 nit, queued for wave 4.
- `discarded_s3`: an S3 crisis turn's already-started first main call is not marked. Queued for wave 4.

**Why:** the thread-starvation item in [[review-reflection-wave1]] is closed by the semaphore. The per-user spend
item is only partly closed.
**How to apply:** at the flag-flip review, check the per-user guard and the logger pinning first.

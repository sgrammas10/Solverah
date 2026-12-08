---
name: review-reflection-wave1
description: Reflection Engine wave-1 review (2026-12-07) and its same-day re-check; what is closed (cancel, pool 32, submit-time deadlines, limit test) and what stays open before the flag goes on
metadata:
  type: project
---

Reviewed llm-features' Reflection Engine wave 1 on 2026-12-07 and approved it with the flag off by default.
Re-checked the same day after llm-features applied the fixes.

**Closed at the re-check:**
- S1: a timed-out call is cancelled with `Future.cancel()`. ThreadPoolExecutor skips a cancelled work item
  (`set_running_or_notify_cancel`), so a cancelled call never runs. `tests/reflection` pins it with a 1-worker pool.
- S2: the pool is 32 = 8 gthread threads x 4 calls per turn. The maximum of 4 holds on every path (S0/S1, S2, S3).
  Waits run from submit time. The pool is created lazily. The first S2 draft is marked `disposition: discarded_s2`.
- S5: `test_both_routes_share_one_rate_limit_bucket` pins `30 per minute;500 per day`.

**Status after wave 2 (see [[review-reflection-wave2]]):**
- Thread starvation is CLOSED by a 3-slot per-worker semaphore that answers 503 when full.
- The per-USER spend cap is PARTLY closed. A daily cap of 100 turns exists, but there is no per-user in-flight guard.
- `_POOL_WORKERS` still has no test tying it to gunicorn `threads`. Queued for wave 4.

**Why:** gthread `timeout=30` does not kill slow requests (see [[gunicorn-26-timeout-semantics]]). On a 1-worker
Starter instance, thread starvation is the real risk at request time.
**How to apply:** check the open items first when reviewing wave 2's real adapter or the flag flip.

Lane DB `solverah_platform` on 5433 has the citext, pg_trgm and vector extensions.

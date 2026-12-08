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

**Still open before flag-on:**
- Thread starvation: a turn holds one of the 8 request threads for up to about 25 s. No per-worker semaphore exists.
- No per-USER spend cap. The limiter is keyed on IP only.
- `_POOL_WORKERS` duplicates gunicorn's `threads = 8` by hand, and no test ties the two together.

**Why:** gthread `timeout=30` does not kill slow requests (see [[gunicorn-26-timeout-semantics]]). On a 1-worker
Starter instance, thread starvation is the real risk at request time.
**How to apply:** check the open items first when reviewing wave 2's real adapter or the flag flip.

Lane DB `solverah_platform` on 5433 has the citext, pg_trgm and vector extensions.

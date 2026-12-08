---
name: reflection-engine-wave1
description: Reflection Engine (Guided Entry) M1 skeleton built 2026-12-07 -- where the seams are, how tests substitute them, and what later waves must fill
metadata:
  type: project
---

Wave 1A (M1 skeleton) built 2026-12-07, uncommitted at hand-off; spec is
`reflection_engine_docs/REFLECTION_ENGINE_BUILD_SPEC.md` §21. llm-features owns the engine.

Seams later waves fill (each is a deliberate stub, not a bug):
- FILLED in wave 2A: `get_structured_llm()` returns the real adapter when `OPENAI_API_KEY` is set, and `prompting.SYSTEM_PROMPT` is Appendix A (see [[reflection-wave2a-adapter-ledger]]). Tests must `delenv OPENAI_API_KEY` before falling through to the real seam.
- `reflection_service.classify_safety` raises `SafetyCheckUnavailable`, so EVERY turn logs "safety check failed twice" and runs at S1 with `safety_check_failed=true`. Wave 4 writes the Appendix B call. Expected noise until then.
- FILLED in waves 2B/2C: V7 reads `data/crisis_cues.yaml`; `validation.REGISTRY` holds V1-V6, V8 (see [[reflection-wave2b-validators]]).

**Why:** provider/model choice (D1) and the safety prompt were out of M1's scope; the control flow (parallel safety+main, S2/S3, re-run, fallback, 24 s budget) is complete.

Review fixes 2026-12-07 (same day): DTOs renamed `ReflectionStart{Request,Response}` / `ReflectionMessage{Request,Response}` because the D-01 guard substring-matches the table-model names in string literals (incl. `__all__`); tests read rows only via `reflection_repository` (never add a test to ALLOWED, never split literals). Pool is lazy (`_executor()`), 32 workers = 8 gunicorn threads x 4 calls max per turn; waits count from SUBMIT time (`_Pending.wait_seconds`); a timed-out queued call is cancelled; an S2-replaced first draft that ran gets `disposition: "discarded_s2"` in `calls` (S3 discard is NOT marked, still `in_flight` -- possible follow-up). Pool work runs in `contextvars.copy_context()` so logs carry the request id.

**How to apply:** tests patch `solverah.infra.llm.get_structured_llm`, `reflection_service.current_config`, `reflection_service.classify_safety`, `validation.REGISTRY` (see `tests/reflection/reflection_support.py`). Give the safety classifier its OWN `FakeStructuredLLM` and key main-call scripts on message content when a draft can be discarded (S2/S3) -- a shared queue races. Flag: `SOLVERAH_REFLECTION_ENABLED` (default off). Hand-offs pending: auth-accounts (export/delete of `reflection_sessions`; repo already has `export_for_user`/`delete_for_user`), core-assessments (D-01 PERSON_SIDE_NAMES). See [[reflection-models-and-pricing]].

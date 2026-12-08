---
name: pending-reflection-engine
description: Uncommitted 20261207_reflection_engine (llm-features, Reflection Engine wave 1) on top of 20261124_profile_onboarding -- reviewed 2026-12-07, APPROVED with should-fix/nits
metadata:
  type: project
---

`20261207_reflection_engine` (llm-features lane; new model.py banner section "Reflection Engine",
placed after ScoringJob and before the shared `updated_at` trigger tuple). Tables:
`reflection_sessions` (uuid PK DEFAULT uuidv7(), user_id FK users ON DELETE CASCADE, state JSONB,
trigger trg_reflection_sessions_updated_at) and `reflection_turns` (bigint IDENTITY ALWAYS, session_id
FK CASCADE, UNIQUE (session_id, turn_number) = the concurrency control, 4 CHECKs). Head before it:
20261124_profile_onboarding (committed 124524a).

Reviewed 2026-12-07 on solverah_schema_mig: empty -> head clean; compare_metadata 0 reflection diffs;
create_all and the chain emit the same 8 updated_at triggers; populated downgrade -1 drops both
tables, keeps solverah_set_updated_at() and the other 7 triggers; re-upgrade clean. Schema cluster
47 passed on solverah_schema. The trigger listener lives INSIDE the lane's section (not the shared
tuple) -- accepted: it keeps the lane inside its section; nothing tests trigger parity.

**Open before commit:** auth-accounts' export/delete wiring (uncommitted in tree; COVERED entry
present for reflection_sessions). Owed by schema-steward: ownership-table row (Reflection Engine ->
llm-features) in .claude/agents/schema-steward.md, rollback-runbook rows for 20261123/20261124/20261207,
ARCHITECTURE data-model mention.

**Why:** next session must know the head moved to 20261207 and what is still owed.
**How to apply:** once committed and the owed docs land, delete this file. Related: [[user-fk-ondelete-convention]]

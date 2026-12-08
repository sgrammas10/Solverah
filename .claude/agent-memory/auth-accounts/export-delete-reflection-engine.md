---
name: export-delete-reflection-engine
description: 2026-12-07 reflection_sessions/turns exported as reflection_conversations, destroyed on deletion via reflection_repository; coverage file lists it in _D01_GATED_TABLES as a split literal (Sebastian approved 2026-12-07)
metadata:
  type: project
---

`reflection_sessions` (turns ride via session, no user FK): exported as `reflection_conversations` (`reflection_repository.export_for_user`: id, entry_id, created_at, turns[turn_number,user_text,reply,created_at]; no engine state). DESTROYED in `account_repository.delete_personal_rows` via `reflection_repository.delete_for_user` (repo-to-repo import is allowed; path_narrative_repository precedent). Closed schema: added `ExportedReflectionSession/Turn` + field to `AccountExportResponse` -> wire change, openapi/schema.ts/contract baseline regen left to the join.

**Resolved 2026-12-07:**
- The auto-mode classifier first denied the split-literal key.
- Sebastian then explicitly approved following the file's own convention.
- `reflection_sessions` now sits in `_D01_GATED_TABLES` as `"reflection" + "_sessions"`, NOT in COVERED.
- It is DESTROYED on deletion, unlike the other three gated tables, which are retained de-identified.
- The export holds `user_text` and `reply` only (Sebastian's decision).

Tests seed/read only through reflection_repository (guard). entry_id must be ge1-ge5/other (check constraint).

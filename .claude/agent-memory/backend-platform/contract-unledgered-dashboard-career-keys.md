---
name: contract-unledgered-dashboard-career-keys
description: RESOLVED by A36 (2026-12-07). 124524a's dashboard careerMoment/careerStatus was caught up in the same re-baseline as the reflection export. A36 is now the standing baseline.
metadata:
  type: project
---

Resolved by A36 in the docs/ARCHITECTURE.md ledger on 2026-12-07. The change is uncommitted on causal_bayesian_model and was captured on `solverah_contract`.
A36 supersedes [[rebaseline-a35-wpll-retired]] as the standing baseline: 156 steps, with names and order unchanged.

A36 moved four steps, each body-only and additive:
- `export` and `export-after-companylens` gained `"reflection_conversations":[]`. This is the reflection export, which holds user_text and reply only.
- `dashboard` and `dashboard-cached` gained `"careerMoment":null,"careerStatus":"employed"`. This is a catch-up for commit 124524a (profile-hub), which had landed without a re-baseline.

**Why the two were bundled:** the orchestrator ruled that the dashboard keys were a known catch-up the 2026-11-24 onboarding work already owed. A baseline that fails on HEAD proves nothing.

**How to apply:** start the next re-baseline from A36. If a feature lane lands a wire change without a re-baseline, the next verify will show it. Name each source separately in the ledger row, and never absorb a change silently.

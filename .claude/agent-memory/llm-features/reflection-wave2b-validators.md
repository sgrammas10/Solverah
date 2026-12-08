---
name: reflection-wave2b-validators
description: Reflection Engine V1-V8 validators -- registered as the turn-loop default in 2C (2026-12-07); V2 'other' note field, V3 post-update evidence with model refs, V7 cue file
metadata:
  type: project
---

`solverah/domain/reflection/validators.py` holds V1-V6, V8; `build_default_validators()` is the set. Since wave 2C (2026-12-07) they ARE registered: `validation.py` imports `validators` at its bottom (circular on purpose), so `validation.REGISTRY` always holds them and a turn with `validators=None` runs them. V7 is `safety.crisis_cue_backstop` over `data/crisis_cues.yaml`.

2C rulings applied:
- Output schema is built from config: `output.main_output_schema(config.question_intents)` (the old `MAIN_OUTPUT_SCHEMA` constant is gone). `answered_topics` is an enum of intent ids; `parse_main_output(raw, intents)` also rejects unknown ids (`output_schema`).
- `question_intent_note` (nullable, required): V2 FAILS `other` without a non-empty note; the passing detail carries the note, so the turn's validator_results log it.
- V3 categories (spec §14 amended 2026-12-07, built 2026-12-08): fact <- observed only; attributed <- observed/reported/unverified/interpretation/concern/unconfirmed_commitment; possible_explanation and unknown evidence back only possibility/unknown. A full 4x8 matrix test pins it.
- V3: new evidence carries a model-chosen `ref` (`n1`); claims cite `evN` or a same-draft ref. V3 applies the draft to a copy via `state.apply_updates_with_refs` (returns `(state, ref->id)`), so removed/dropped evidence is uncitable. The parser rejects duplicate refs and refs shaped `ev\d+`. Refs are never stored.
- V8 passes with a `warning:` detail; it lands in validator_results like any passing result.
- `other` still cannot repeat (spec V2 exempts only fit_check/confirm_reflection).

**Why:** spec §14 + orchestrator rulings 2026-12-07. **How to apply:** API tests whose scripted drafts ask an intent need it in the test config (`API_INTENTS` in test_reflection_api.py). See [[reflection-wave2c-m2-run]] for what the live run showed about V3.

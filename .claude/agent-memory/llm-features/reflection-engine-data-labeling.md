---
name: reflection-engine-data-labeling
description: Reflection Engine data/ YAML (wave 1B, 2026-12-07) - labeling calls made for E4/E5 records and the questions left open for the orchestrator
metadata:
  type: project
---

Wave 1B (2026-12-07) wrote `solverah/domain/reflection/data/*.yaml` by transcription; Entries 1-3 come in later waves. Judgment calls made, pending orchestrator/Sebastian review:

- E4 understanding checks are all `derived`, not `approved_example`, although spec §20 reads as if they were approved. The package's status lines approve closings only, and 9 of 12 checks are third-person summaries.
- E4 closings: `approved_example` for 04, 05, 06, 09, 10, 12 (the package marks them "Approved closing"). The working versions (01, 02, 03, 07, 08, 11) are `derived`, kind `closing`. The `working_version` kind is unused.
- E5 `key_distinction` holds the catalog's `tested_context`, because Entry 5 has no primary-test column. The six exact approved lines use a new example kind, `guidance`.
- E4-11's working closing says "hasn't given you a reason to believe your position is at risk", which conflicts with C5. The sentence is kept verbatim with a note.
- The handoff's E4 scenario 5 direction (skipped steps, wrongdoing) describes a values/ethics conflict. The package's E4-05 is a religious-accommodation case. This was flagged and not resolved.

**Why:** spec §0 item 4 says not to invent approved content. When unsure, use `derived`.
**How to apply:** in later waves (E1-E3 records, fixtures), keep the same conventions unless the orchestrator has ruled otherwise. Generator scripts are not kept in the repo; `scenarios.yaml` is now hand-edited. See [[pdf-text-extraction]].

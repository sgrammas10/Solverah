"""The Reflection Engine's pure core (reflection_engine_docs/REFLECTION_ENGINE_BUILD_SPEC.md).

No Flask, SQLAlchemy, model or provider imports (``tests/test_layering.py``).
No link to the match model or to assessment data (spec 5.3, A10).

* ``vocab``      -- closed vocabularies: moves, evidence categories, intents,
                    safety levels, entries.
* ``state``      -- the per-session state document and ``apply_updates``.
* ``output``     -- the main-call output schema (7.2) and its parser.
* ``safety``     -- the safety result type and the V7 backstop hook.
* ``validation`` -- the validator hook; the registry is empty until wave 2.
* ``library``    -- loaders for ``data/*.yaml``.
* ``prompting``  -- message assembly for the main call.
"""

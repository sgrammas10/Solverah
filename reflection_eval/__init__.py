"""The Reflection Engine eval harness (build spec sections 16 and 21.4, milestone M4).

Run by hand, with live keys, from the repo root::

    python -m reflection_eval.run --mode known --out <a directory outside the repo>

It is NOT part of the test suite: ``pytest.ini`` collects ``tests/`` only, and
nothing in this package is named ``test_*.py``. The deterministic tests OF the
harness (the loader, the grader's parsing and prompt isolation, the report
arithmetic, the known-reply coverage guard) live in ``tests/reflection/`` and
run on ``FakeStructuredLLM``.

What is here:

* ``fixtures/*.yaml`` -- conversations and what each turn must show (16.1).
* ``known_replies/*.yaml`` -- for every graded assertion, a reply written to
  fail it and a reply written to pass the whole turn (16.3: a check that
  cannot fail is not a check).
* :mod:`.fixtures` -- the loader and its schema checks.
* :mod:`.checks` -- the code assertions (16.2 layer 1).
* :mod:`.grader` and ``grader_prompt.txt`` -- the graded assertions (layer 2):
  a separate model call that never sees the engine's prompt.
* :mod:`.report` -- pass counts, the gate rule, the known-reply tables, costs.
* :mod:`.run` -- the command line.

Model calls go through ``solverah.infra.llm`` only (the structured-output seam
and the D3 spend ledger); a turn runs through
``reflection_service.run_turn_without_storage``. There is no database here.
"""

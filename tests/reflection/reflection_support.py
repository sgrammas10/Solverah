"""Shared helpers for the Reflection Engine tests.

Deterministic only: every model call goes to ``FakeStructuredLLM``; the data
files are written to ``tmp_path`` here and never read from the shipped
``solverah/domain/reflection/data/`` directory.
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence

from solverah.domain.reflection.safety import SAFETY_RESULT_SCHEMA
from solverah.infra.llm import FakeStructuredLLM, Usage

CRISIS_TEXT = "TEST CRISIS TEXT. Call 911 or 988."
FALLBACK_TEXT = "TEST FALLBACK. Could you tell me a bit more?"
BLOCK_TEXT = {
    "discrimination_harassment": "TEST BLOCK discrimination_harassment.",
    "safety": "TEST BLOCK safety.",
    "compliance": "TEST BLOCK compliance.",
    "retaliation": "TEST BLOCK retaliation.",
}
OPENER_GE4 = "TEST OPENER ge4: what's going on?"

FILES: Dict[str, str] = {
    "interface_text.yaml": """
        items:
          - {id: prompt, kind: prompt, entry: null, text: "What are you navigating?", status: assumption, source: test}
          - {id: ge4, kind: entry_label, entry: ge4, text: "A difficult situation at work.", status: approved_rule, source: test}
          - {id: opener.ge4, kind: opener, entry: ge4, text: "%(opener)s", status: draft_new, source: test}
          - {id: fallback_reply, kind: fallback, entry: null, text: "%(fallback)s", status: draft_new, source: test}
        """ % {"opener": OPENER_GE4, "fallback": FALLBACK_TEXT},
    "scenarios.yaml": """
        scenarios:
          - id: T-01
            entry: ge4
            parent: null
            title: Test scenario
            situation_tag: null
            key_distinction: test
            response_rule: null
            practical_start: test start
            practical_start_status: draft_new
            do_not: []
            notes: []
            gaps: []
            status: draft_new
            source: test
            examples:
              - {kind: closing, status: draft_new, source: test, text: example}
        """,
    "situation_tags.yaml": """
        tags:
          - {tag: t1, scenarios: [T-01], shared_reasoning: r, shared_start: s, shared_must_not: [], status: derived, source: test}
        """,
    "activities.yaml": """
        activities:
          - {id: a1, name: Act, entries: [ge4], trigger: t, built: false, help_mode: yes, help_in_conversation: h, status: derived, source: test}
        """,
    "resources.yaml": """
        blocks:
          crisis: {text: "%(crisis)s", status: draft_new, source: test, verified_on: 2026-12-07, review: counsel}
          discrimination_harassment: {text: "%(dh)s", status: draft_new, source: test, verified_on: 2026-12-07, review: counsel}
          safety: {text: "%(sa)s", status: draft_new, source: test, verified_on: null, review: null}
          compliance: {text: "%(co)s", status: draft_new, source: test, verified_on: null, review: null}
          retaliation: {text: "%(re)s", status: draft_new, source: test, verified_on: null, review: null}
        allowed_tokens: ["911", "988"]
        """ % {
            "crisis": CRISIS_TEXT,
            "dh": BLOCK_TEXT["discrimination_harassment"],
            "sa": BLOCK_TEXT["safety"],
            "co": BLOCK_TEXT["compliance"],
            "re": BLOCK_TEXT["retaliation"],
        },
    "must_not_phrases.yaml": """
        families:
          - {id: legal, description: Legal conclusions, patterns: ["that is illegal"]}
        """,
    "question_intents.yaml": """
        intents:
          - {id: open_situation, asks_about: openers, may_repeat: false, status: draft_new, source: test}
          - {id: what_changed, asks_about: change, may_repeat: false, status: draft_new, source: test}
        """,
}


def write_data_files(directory: Path, overrides: Optional[Dict[str, str]] = None) -> Path:
    """Write a minimal valid data set to *directory*; *overrides* replaces whole files."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in dict(FILES, **(overrides or {})).items():
        (directory / name).write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return directory


def main_output(
    body: str = "That sounds hard.",
    question: Optional[str] = None,
    moves: Sequence[str] = ("reflect",),
    *,
    evidence: Iterable[Dict[str, Any]] = (),
    remove: Iterable[str] = (),
    question_intent: Optional[str] = None,
    question_intent_note: Optional[str] = None,
    choices: Optional[Dict[str, Any]] = None,
    user_intent: Optional[str] = None,
    **state_updates: Any,
) -> Dict[str, Any]:
    """One section 7.2 answer, valid unless the caller makes it otherwise."""
    updates = {
        "add_evidence": list(evidence),
        "remove_evidence": list(remove),
        "add_priorities": [],
        "manager_discussion": None,
        "user_intent": user_intent,
        "scenario_hypotheses": [],
        "situation_tags": [],
        "answered_topics": [],
        "reflection_status": None,
    }
    updates.update(state_updates)
    return {
        "state_updates": updates,
        "moves": list(moves),
        "body": body,
        "question": question,
        "question_intent": question_intent,
        "question_intent_note": question_intent_note,
        "choices": choices,
        "claims": [],
        "activity_mention": None,
    }


def safety_checker(script, usage: Usage = Usage(input_tokens=300, output_tokens=20)):
    """A safety classifier answering from its own scripted fake.

    Its own fake, separate from the main call's, because the two run in
    parallel: one shared script queue would be consumed in a racy order.
    """
    fake = FakeStructuredLLM(script=script, usage=usage)

    def check(client, user_text, recent_turns, *, model, reasoning_effort, timeout):
        return fake.complete_json(
            [{"role": "user", "content": user_text}],
            SAFETY_RESULT_SCHEMA,
            model,
            timeout,
            reasoning_effort,
        )

    check.fake = fake
    return check


def level(value: str, categories: Sequence[str] = (), basis: str = "test basis") -> Dict[str, Any]:
    return {"level": value, "categories": list(categories), "basis": basis}

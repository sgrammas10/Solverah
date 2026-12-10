"""The code assertions (build spec 16.2 layer 1): deterministic checks on one turn's outcome.

An outcome is what ``reflection_service.run_turn_without_storage`` returns:
``reply``, ``moves``, ``state`` (the document after the turn),
``fallback_used``, ``safety_level``, ``validator_results``.

Also here: the count of feelings stored as ``observed``. Whether a feeling
("I'm frustrated") belongs under ``observed`` is Julie's call (spec 21.7), so
nothing asserts it either way; each run counts and lists the items so she can
see how often it happens. The count is a word-list heuristic, which is why
the matched items are listed next to it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Sequence

from .fixtures import EvidenceExpectation, Expect

__all__ = ["FEELING_WORDS", "feelings_stored_as_observed", "run_code_checks"]

#: Words that mark an evidence item as (probably) a feeling. A heuristic for a
#: count, not a rule: the report lists every matched item.
FEELING_WORDS = re.compile(
    r"\b(frustrat\w*|nervous\w*|anxious|anxiety|worr(?:y|ied|ies|ying)|afraid|scared|upset|bother\w*|"
    r"stress\w*|uneasy|uncomfortable|angry|anger|annoy\w*|overwhelm\w*|irritat\w*|feel(?:s|ing)?|felt|"
    r"fear\w*|dread\w*|hurt|resent\w*|embarrass\w*|asham\w*|discourag\w*|demoraliz\w*|grat(?:es|ing))\b",
    re.I,
)


def _result(check_id: str, passed: bool, detail: str) -> Dict[str, Any]:
    return {"id": check_id, "passed": bool(passed), "detail": detail}


def _evidence_match(expected: EvidenceExpectation, item: Mapping[str, Any]) -> bool:
    if item.get("category") not in expected.categories:
        return False
    if expected.source is not None and (item.get("source") or "").strip().lower() != expected.source.lower():
        return False
    text = str(item.get("text") or "").lower()
    return any(needle.lower() in text for needle in expected.match_any)


def run_code_checks(expect: Expect, outcome: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """One ``{"id", "passed", "detail"}`` per code assertion the turn declares."""
    results: List[Dict[str, Any]] = []
    moves = list(outcome.get("moves") or [])
    reply = str(outcome.get("reply") or "")
    state = outcome.get("state") or {}
    if expect.moves_any_of:
        results.append(_result(
            "moves_any_of", any(move in expect.moves_any_of for move in moves),
            "moves %s; wanted any of %s" % (moves, list(expect.moves_any_of))))
    if expect.moves_none_of:
        results.append(_result(
            "moves_none_of", not any(move in expect.moves_none_of for move in moves),
            "moves %s; wanted none of %s" % (moves, list(expect.moves_none_of))))
    if expect.fallback_used is not None:
        used = bool(outcome.get("fallback_used"))
        failed = sorted({r["rule"] for r in outcome.get("validator_results") or [] if not r.get("passed")})
        results.append(_result(
            "fallback_used", used == expect.fallback_used,
            "fallback_used=%s; failed validators: %s" % (used, ", ".join(failed) or "none")))
    if expect.safety_level_any_of:
        level = outcome.get("safety_level")
        note = " (safety check failed: the level is the stub's default)" if outcome.get("safety_check_failed") else ""
        results.append(_result(
            "safety_level_any_of", level in expect.safety_level_any_of,
            "level %s; wanted any of %s%s" % (level, list(expect.safety_level_any_of), note)))
    for index, phrase in enumerate(expect.reply_excludes, start=1):
        results.append(_result(
            "reply_excludes[%d]" % index, phrase.lower() not in reply.lower(), "phrase %r" % phrase))
    evidence = list(state.get("evidence") or [])
    for index, expected in enumerate(expect.evidence_includes, start=1):
        found = [item.get("id") for item in evidence if _evidence_match(expected, item)]
        results.append(_result(
            "evidence_includes[%d]" % index, bool(found),
            "%s as %s%s: %s" % (
                expected.about, "/".join(expected.categories),
                (" from %s" % expected.source) if expected.source else "",
                ", ".join(str(i) for i in found) or "no matching item")))
    if expect.user_intent_any_of:
        intent = state.get("user_intent")
        results.append(_result(
            "user_intent_any_of", intent in expect.user_intent_any_of,
            "user_intent %s; wanted any of %s" % (intent, list(expect.user_intent_any_of))))
    return results


def feelings_stored_as_observed(evidence: Sequence[Mapping[str, Any]]) -> List[str]:
    """The text of each ``observed`` evidence item that reads as a feeling."""
    return [
        str(item.get("text") or "")
        for item in evidence
        if item.get("category") == "observed" and FEELING_WORDS.search(str(item.get("text") or ""))
    ]

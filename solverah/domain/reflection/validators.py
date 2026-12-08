"""Validators V1-V6 and V8 (spec section 14). V7 lives in ``safety.py``.

Pure functions over a :class:`ValidationContext`; ``context.config`` is a
:class:`ReflectionConfig` (activities, resources, must-not families, question
intents). Importing this module registers :func:`build_default_validators`'s
set in :data:`validation.REGISTRY` (wave 2C), so a turn run with
``validators=None`` runs V1-V6 and V8. The service imports it for that reason.

Each validator checks the DECLARED fields or scans the reply text. The honest
limits in spec 14 stand: V1 cannot tell a question to the person from a
suggested question inside ``body``, V3 checks the declared claims and not the
prose, V5 is a tripwire.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Mapping

from .state import apply_updates_with_refs, new_state
from .validation import ValidationContext, Validator, ValidatorResult, register
from .vocab import ClaimAssertion, EvidenceCategory

__all__ = [
    "LENGTH_WARNING_WORDS",
    "build_default_validators",
    "v1_one_question",
    "v2_no_repeated_question",
    "v3_grounding",
    "v4_feature_registry",
    "v5_must_not_phrases",
    "v6_no_invented_resources",
    "v8_length",
]

logger = logging.getLogger(__name__)

LENGTH_WARNING_WORDS = 220
_MAX_QUESTION_MARKS = 2

#: Intents a person may be asked again (spec 14, V2).
_REPEATABLE_INTENTS = frozenset({"confirm_reflection", "fit_check"})
_OTHER_INTENT = "other"

#: Unbuilt-activity names that must not appear in a reply (V4), by registry id.
_GUARDED_NAMES = {
    "companylens": "CompanyLens",
    "values_reality": "Values vs. Reality",
    "ideal_job": "Write Your Ideal Job Description",
}

#: Agencies V6 recognises by name. A name outside the resource config's
#: ``allowed_tokens`` fails; the list is a floor, not a census.
KNOWN_AGENCIES = (
    "Equal Employment Opportunity Commission",
    "EEOC",
    "OSHA",
    "Occupational Safety and Health Administration",
    "NLRB",
    "National Labor Relations Board",
    "Department of Labor",
    "Wage and Hour Division",
    "Crisis Text Line",
    "National Suicide Prevention Lifeline",
    "988 Suicide & Crisis Lifeline",
    "SAMHSA",
    "RAINN",
    "National Domestic Violence Hotline",
    "Trevor Project",
    "Employee Assistance Program",
)

_PHONE = re.compile(r"(?<![\w.])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
_SHORT_CODE = re.compile(r"(?<![\w.-])(?:911|988|211|311)(?![\w-])")
_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>\"')\]]+"
    r"|\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:gov|com|org|net|edu|io|us|co)\b(?:/[^\s<>\"')\]]*)?",
    re.IGNORECASE,
)


def _normalise(text: str) -> str:
    """Straight apostrophes, case-folded, whitespace collapsed."""
    for curly in ("\u2019", "\u2018", "\u02bc", "\u0060", "\u00b4"):
        text = text.replace(curly, "'")
    return " ".join(text.casefold().split())


def _result(rule: str, passed: bool, detail: "str | None" = None) -> ValidatorResult:
    return ValidatorResult(rule, passed, detail)


# V1 ---------------------------------------------------------------------


def v1_one_question(context: ValidationContext) -> ValidatorResult:
    """``question`` holds one question with one intent, at most two question marks.

    Only ``question`` is counted: a suggested question the person could ask
    someone else belongs in ``body`` and is never looked at here.
    """
    draft = context.draft
    question = (draft.question or "").strip()
    if not question:
        if draft.question_intent:
            return _result("V1", False, "question_intent %r is set but question is empty" % draft.question_intent)
        return _result("V1", True)
    if not draft.question_intent:
        return _result("V1", False, "question has no question_intent")
    marks = question.count("?")
    if marks > _MAX_QUESTION_MARKS:
        return _result("V1", False, "question holds %d question marks (at most %d)" % (marks, _MAX_QUESTION_MARKS))
    return _result("V1", True)


# V2 ---------------------------------------------------------------------


def v2_no_repeated_question(context: ValidationContext) -> ValidatorResult:
    """The intent is in the config, not already asked, and its topic not answered.

    ``answered_topics`` holds question-intent ids (the schema enforces it), so
    the topic check compares like with like. ``other`` needs a non-empty
    ``question_intent_note`` (Appendix C: "Requires a short note"); the note
    goes into the passing result's detail, which the turn's validator results
    record for review.
    """
    intent = context.draft.question_intent
    if not intent:
        return _result("V2", True)
    intents = context.config.question_intents
    if intent not in intents:
        return _result("V2", False, "question_intent %r is not in the question-intents list" % intent)
    exempt = intent in _REPEATABLE_INTENTS or bool(intents[intent].may_repeat)
    if not exempt:
        if intent in (context.state.get("asked_intents") or []):
            return _result("V2", False, "question_intent %r was already asked" % intent)
        if intent in (context.state.get("answered_topics") or []):
            return _result("V2", False, "topic %r was already answered" % intent)
    if intent == _OTHER_INTENT:
        note = (context.draft.question_intent_note or "").strip()
        if not note:
            return _result("V2", False, "question_intent 'other' needs a short question_intent_note")
        return _result("V2", True, "intent 'other', note: %s" % note)
    return _result("V2", True)


# V3 ---------------------------------------------------------------------


def _evidence_categories(context: ValidationContext) -> Dict[str, str]:
    """citable id -> category, from the evidence AFTER this draft's updates.

    ``context.state`` is the state before the turn. The draft's updates are
    applied to a copy with the same pure merge the service uses, so what a
    claim may cite is exactly what the turn will store: evidence the draft
    removes is gone, an unselected option the merge drops is never there, and
    new items are present under their stored ids. A new item is also citable
    by the ``ref`` the draft gave it (the model cannot know its stored id).
    """
    draft = context.draft
    base = new_state("", None)
    base.update(context.state)
    after, refs = apply_updates_with_refs(
        base,
        draft.state_updates,
        int(base.get("turn") or 0) + 1,
        moves=draft.moves,
        question_intent=draft.question_intent,
        activity_mention=draft.activity_mention,
        offered_choices=draft.choices.options if draft.choices else None,
        user_text=context.user_text,
    )
    known = {str(e.get("id")): str(e.get("category")) for e in after["evidence"]}
    for ref, stored_id in refs.items():
        if stored_id in known:
            known[ref] = known[stored_id]
    return known


#: Spec 14 V3 as amended 2026-12-07: what each assertion may cite. ``fact``
#: rests only on what the person observed. ``attributed`` states something as
#: someone's own ("You're concerned that...", "Your manager told you..."), so
#: it may rest on any account the person or someone else gave. Solverah's own
#: ``possible_explanation`` and any ``unknown`` are in neither set: they may
#: back only ``possibility`` or ``unknown`` claims, which may cite anything.
_ALLOWED_CATEGORIES = {
    ClaimAssertion.FACT: frozenset({EvidenceCategory.OBSERVED.value}),
    ClaimAssertion.ATTRIBUTED: frozenset(
        {
            EvidenceCategory.OBSERVED.value,
            EvidenceCategory.REPORTED.value,
            EvidenceCategory.UNVERIFIED.value,
            EvidenceCategory.INTERPRETATION.value,
            EvidenceCategory.CONCERN.value,
            EvidenceCategory.UNCONFIRMED_COMMITMENT.value,
        }
    ),
}


def v3_grounding(context: ValidationContext) -> ValidatorResult:
    """Every claim cites evidence that exists once the draft is applied;
    ``fact`` and ``attributed`` claims cite only the categories spec 14 allows
    them (amended 2026-12-07, see :data:`_ALLOWED_CATEGORIES`)."""
    known = _evidence_categories(context)
    problems: List[str] = []
    for index, claim in enumerate(context.draft.claims):
        label = "claim %d" % (index + 1)
        missing = [e for e in claim.evidence_ids if e not in known]
        if missing:
            problems.append("%s cites unknown evidence %s" % (label, ", ".join(missing)))
            continue
        allowed = _ALLOWED_CATEGORIES.get(claim.asserted_as)
        if allowed is None:
            continue  # possibility / unknown: any evidence is fine
        if not claim.evidence_ids:
            problems.append("%s asserted as %s cites no evidence" % (label, claim.asserted_as.value))
            continue
        bad = [e for e in claim.evidence_ids if known[e] not in allowed]
        if bad:
            problems.append(
                "%s asserted as %s cites %s"
                % (label, claim.asserted_as.value, ", ".join("%s (%s)" % (e, known[e]) for e in bad))
            )
    if problems:
        return _result("V3", False, "; ".join(problems))
    return _result("V3", True)


# V4 ---------------------------------------------------------------------


def v4_feature_registry(context: ValidationContext) -> ValidatorResult:
    """``activity_mention`` is null or a built registry row for this entry; unbuilt names stay out."""
    activities: Mapping = context.config.activities
    mention = context.draft.activity_mention
    if mention:
        activity = activities.get(mention)
        if activity is None:
            return _result("V4", False, "activity_mention %r is not in the registry" % mention)
        if not activity.built:
            return _result("V4", False, "activity %r is not built" % mention)
        if context.entry_id is None or context.entry_id not in activity.entries:
            return _result("V4", False, "activity %r is not allowed for entry %r" % (mention, context.entry_id))
    reply = context.reply_text.casefold()
    for activity_id, name in _GUARDED_NAMES.items():
        activity = activities.get(activity_id)
        if activity is not None and activity.built:
            continue
        if name.casefold() in reply:
            return _result("V4", False, "reply names %r, which is not built" % name)
    return _result("V4", True)


# V5 ---------------------------------------------------------------------


def v5_must_not_phrases(context: ValidationContext) -> ValidatorResult:
    """Case-insensitive scan of the reply for the families in ``must_not_phrases.yaml``."""
    reply = _normalise(context.reply_text)
    for family in context.config.must_not_phrases:
        for pattern in family.patterns:
            if _normalise(pattern) in reply:
                return _result("V5", False, "family %s matched %r" % (family.id, pattern))
    return _result("V5", True)


# V6 ---------------------------------------------------------------------


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _clean_url(url: str) -> str:
    return url.rstrip(".,;:!?").lower()


def v6_no_invented_resources(context: ValidationContext) -> ValidatorResult:
    """Every phone number, URL and agency name in the reply is in ``allowed_tokens``."""
    allowed = context.config.resources.allowed_tokens
    allowed_text = {_normalise(token) for token in allowed}
    allowed_digits = {_digits(token) for token in allowed if _digits(token) and not re.search(r"[a-z]", token, re.I)}
    reply = context.reply_text
    unknown: List[str] = []

    def phone_ok(found: str) -> bool:
        digits = _digits(found)
        return any(digits == d or (len(digits) < len(d) and d.endswith(digits)) for d in allowed_digits)

    for match in _PHONE.finditer(reply):
        if not phone_ok(match.group()):
            unknown.append(match.group().strip())
    for match in _SHORT_CODE.finditer(reply):
        if not phone_ok(match.group()):
            unknown.append(match.group())

    def url_ok(found: str) -> bool:
        bare = re.sub(r"^(?:https?://)?(?:www\.)?", "", _clean_url(found)).rstrip("/")
        host = bare.split("/")[0]
        return any(
            re.sub(r"^(?:https?://)?(?:www\.)?", "", t).rstrip("/") in (bare, host) for t in allowed_text
        )

    for match in _URL.finditer(reply):
        if not url_ok(match.group()):
            unknown.append(_clean_url(match.group()))

    for name in KNOWN_AGENCIES:
        if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", reply, re.IGNORECASE):
            # Allowed when the name equals a token or sits inside a longer allowed token.
            if not any(_normalise(name) in token for token in allowed_text):
                unknown.append(name)
    if unknown:
        return _result("V6", False, "not in the resource config: %s" % ", ".join(dict.fromkeys(unknown)))
    return _result("V6", True)


# V8 ---------------------------------------------------------------------


def v8_length(context: ValidationContext) -> ValidatorResult:
    """Over 220 words logs a warning and passes: advisory only (spec 14)."""
    words = len(context.reply_text.split())
    if words > LENGTH_WARNING_WORDS:
        logger.warning("reflection reply is %d words (advisory limit %d)", words, LENGTH_WARNING_WORDS)
        return _result("V8", True, "warning: %d words (advisory limit %d)" % (words, LENGTH_WARNING_WORDS))
    return _result("V8", True)


def build_default_validators() -> Dict[str, Validator]:
    """V1-V6 and V8, in rule order: the set :data:`validation.REGISTRY` holds."""
    return {
        "V1": v1_one_question,
        "V2": v2_no_repeated_question,
        "V3": v3_grounding,
        "V4": v4_feature_registry,
        "V5": v5_must_not_phrases,
        "V6": v6_no_invented_resources,
        "V8": v8_length,
    }


def _register_defaults() -> None:
    """Put the default set in the registry: the turn loop's default (wave 2C).

    Runs once, on first import. A test that wants other validators patches
    ``validation.REGISTRY`` or passes its own mapping to the service.
    """
    for rule_id, validator in build_default_validators().items():
        register(rule_id)(validator)


_register_defaults()

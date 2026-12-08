"""The main-call output contract (spec section 7.2) and its parser.

:func:`main_output_schema` is what the service hands the provider's
structured-output mode; it is built from the question-intent ids in config, so
``answered_topics`` is an enum of those ids (wave 2C ruling: an answered topic
is named with the same id a question is, so V2 compares like with like).
:func:`parse_main_output` is what the service trusts:
structured-output modes differ in how strictly they hold to a schema, so the
answer is parsed and checked here whatever the provider claims. A draft that
fails here is treated like a draft that fails a validator -- re-run once with
the reason named, then the fallback reply.

What is rejected here is STRUCTURE, not conduct:

* a missing or mistyped field, an unknown move, evidence category, claim
  assertion, user intent, manager-discussion status or reflection status;
* ``ask`` combined with ``close`` (section 7.3 forbids it);
* a ``choices`` move with no options, or options with no ``choices`` move;
* nothing to send (empty body and no question);
* an ``answered_topics`` id that is not a question intent (when the parser is
  given the intents);
* two new evidence items with the same ``ref``, or a ``ref`` shaped like a
  stored evidence id (``ev3``), which a claim could not tell apart;
* a ``reported`` evidence item whose source is ``self`` (section 6.2:
  reported means someone else told the person). This one fails with rule id
  ``evidence_source`` instead of ``output_schema``, so the re-run
  instruction names it (2026-12-08 ruling).

Each new evidence item carries a ``ref`` the model chooses (``n1``, ``n2``):
a claim in the same draft cites the new item by that ref, because its stored
id (``ev<n>``) is only assigned when the update is applied
(``state.apply_updates_with_refs`` returns the ref -> id map).

Conduct rules -- one question (V1), no repeats (V2), grounding (V3) and the
rest -- are validators (``validation.py``, filled in wave 2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .vocab import (
    ClaimAssertion,
    EvidenceCategory,
    ManagerDiscussionStatus,
    Move,
    ReflectionStatus,
    UserIntent,
    parse_enum,
)

__all__ = [
    "EVIDENCE_SOURCE_RULE",
    "Choices",
    "Claim",
    "EvidenceUpdate",
    "HypothesisUpdate",
    "MainOutput",
    "ManagerDiscussionUpdate",
    "OutputInvalid",
    "PriorityUpdate",
    "StateUpdates",
    "compose_reply",
    "main_output_schema",
    "parse_main_output",
]

#: Defensive caps on model-written strings stored in the state document. Not
#: wording rules -- a cap the model hits is a sign the draft is wrong, and the
#: text is truncated rather than the turn failed.
_MAX_ITEM_CHARS = 600
_MAX_LIST_ITEMS = 50


def _nullable(schema: Dict[str, Any]) -> Dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _enum(values: List[str]) -> Dict[str, Any]:
    # Every enum states its type: the portable strict-mode shape.
    return {"type": "string", "enum": values}


_STRING = {"type": "string"}
_STRING_LIST = {"type": "array", "items": _STRING}

#: A ``ref`` may not look like a stored evidence id, or a claim citing it
#: would be ambiguous.
_STORED_ID = re.compile(r"^ev\d+$", re.IGNORECASE)

#: The rule id a ``reported``/``self`` evidence item fails with (spec 6.2):
#: re-runnable, named in the re-run instruction like a validator.
EVIDENCE_SOURCE_RULE = "evidence_source"
_SELF_SOURCE = "self"


def main_output_schema(question_intents: Iterable[str]) -> Dict[str, Any]:
    """JSON Schema (2020-12) equivalent to section 7.2 for these intent ids.

    *question_intents* is the config's intent list (ids, or the mapping keyed
    by id). The shape is what strict structured-output modes accept unchanged:
    every property required, nullable fields as ``anyOf [..., null]``,
    ``additionalProperties: false`` on every object, and every enum typed.
    ``tests/reflection`` pins the conformance against the adapter's
    strict-mode checker in ``infra/llm``.

    The same ids always give an equal schema (memoised), so the adapter's
    schema-hash cache key is stable while the intents file is.

    Raises:
        ValueError: no intent ids.
    """
    ids = tuple(question_intents)
    if not ids:
        raise ValueError("the main output schema needs at least one question intent")
    return _schema(ids)


@lru_cache(maxsize=4)
def _schema(intent_ids: Tuple[str, ...]) -> Dict[str, Any]:
    return _build_schema(list(intent_ids))


def _build_schema(intent_ids: List[str]) -> Dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "state_updates",
            "moves",
            "body",
            "question",
            "question_intent",
            "question_intent_note",
            "choices",
            "claims",
            "activity_mention",
        ],
        "properties": {
            "state_updates": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "add_evidence",
                    "remove_evidence",
                    "add_priorities",
                    "manager_discussion",
                    "user_intent",
                    "scenario_hypotheses",
                    "situation_tags",
                    "answered_topics",
                    "reflection_status",
                ],
                "properties": {
                    "add_evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["ref", "text", "category", "source"],
                            "properties": {
                                "ref": _STRING,
                                "text": _STRING,
                                "category": _enum([c.value for c in EvidenceCategory]),
                                "source": _nullable(_STRING),
                            },
                        },
                    },
                    "remove_evidence": _STRING_LIST,
                    "add_priorities": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "sensitive"],
                            "properties": {"text": _STRING, "sensitive": {"type": "boolean"}},
                        },
                    },
                    "manager_discussion": _nullable(
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["status", "summary"],
                            "properties": {
                                "status": _enum([s.value for s in ManagerDiscussionStatus]),
                                "summary": _nullable(_STRING),
                            },
                        }
                    ),
                    "user_intent": _nullable(_enum([i.value for i in UserIntent])),
                    "scenario_hypotheses": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["scenario_id", "weight"],
                            "properties": {
                                "scenario_id": _STRING,
                                "weight": {"type": "number", "minimum": 0, "maximum": 1},
                            },
                        },
                    },
                    "situation_tags": _STRING_LIST,
                    "answered_topics": {"type": "array", "items": _enum(intent_ids)},
                    "reflection_status": _nullable(_enum([s.value for s in ReflectionStatus])),
                },
            },
            "moves": {
                "type": "array",
                "minItems": 1,
                "items": _enum([m.value for m in Move]),
            },
            "body": _STRING,
            "question": _nullable(_STRING),
            "question_intent": _nullable(_STRING),
            "question_intent_note": _nullable(_STRING),
            "choices": _nullable(
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["prompt", "options", "multi"],
                    "properties": {
                        "prompt": _STRING,
                        "options": _STRING_LIST,
                        "multi": {"type": "boolean"},
                    },
                }
            ),
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text", "evidence_ids", "asserted_as"],
                    "properties": {
                        "text": _STRING,
                        "evidence_ids": _STRING_LIST,
                        "asserted_as": _enum([a.value for a in ClaimAssertion]),
                    },
                },
            },
            "activity_mention": _nullable(_STRING),
        },
    }


class OutputInvalid(ValueError):
    """The model's answer does not satisfy section 7.2.

    ``rule_id`` is what the re-run instruction names and what the turn log
    records, in the same slot a failed validator's rule id goes:
    ``output_schema`` for a structural fault, :data:`EVIDENCE_SOURCE_RULE` for
    a ``reported`` item whose source is ``self``.
    """

    rule_id = "output_schema"

    def __init__(self, reason: str, rule_id: Optional[str] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        if rule_id is not None:
            self.rule_id = rule_id


@dataclass(frozen=True)
class EvidenceUpdate:
    text: str
    category: EvidenceCategory
    source: Optional[str]
    #: The model's temporary id for this item, so a claim in the same draft can
    #: cite it before it has a stored id. Never stored in the state.
    ref: Optional[str] = None


@dataclass(frozen=True)
class PriorityUpdate:
    text: str
    sensitive: bool


@dataclass(frozen=True)
class ManagerDiscussionUpdate:
    status: ManagerDiscussionStatus
    summary: Optional[str]


@dataclass(frozen=True)
class HypothesisUpdate:
    scenario_id: str
    weight: float


@dataclass(frozen=True)
class StateUpdates:
    add_evidence: Tuple[EvidenceUpdate, ...] = ()
    remove_evidence: Tuple[str, ...] = ()
    add_priorities: Tuple[PriorityUpdate, ...] = ()
    manager_discussion: Optional[ManagerDiscussionUpdate] = None
    user_intent: Optional[UserIntent] = None
    scenario_hypotheses: Tuple[HypothesisUpdate, ...] = ()
    situation_tags: Tuple[str, ...] = ()
    answered_topics: Tuple[str, ...] = ()
    reflection_status: Optional[ReflectionStatus] = None


@dataclass(frozen=True)
class Choices:
    prompt: str
    options: Tuple[str, ...]
    multi: bool

    def to_dict(self) -> Dict[str, Any]:
        return {"prompt": self.prompt, "options": list(self.options), "multi": self.multi}


@dataclass(frozen=True)
class Claim:
    text: str
    evidence_ids: Tuple[str, ...]
    asserted_as: ClaimAssertion


@dataclass(frozen=True)
class MainOutput:
    """One parsed main-call answer."""

    state_updates: StateUpdates
    moves: Tuple[Move, ...]
    body: str
    question: Optional[str]
    question_intent: Optional[str]
    choices: Optional[Choices] = None
    claims: Tuple[Claim, ...] = field(default_factory=tuple)
    activity_mention: Optional[str] = None
    #: What an ``other`` question asks about (Appendix C: "Requires a short
    #: note"). V2 fails ``other`` without one and logs it.
    question_intent_note: Optional[str] = None

    @property
    def reply_text(self) -> str:
        """Body and question joined -- the model-written part of the reply."""
        return compose_reply(self.body, self.question)


def compose_reply(body: str, question: Optional[str], *, between: Tuple[str, ...] = ()) -> str:
    """Join the parts of a reply with blank lines, skipping empty ones.

    *between* goes after the body and before the question: that is where the
    service puts resource blocks (ASSUMPTION, wave 1: section 13.3 says code
    appends them "after the model's body"; putting them before the question
    keeps the person's question as the last thing they read).
    """
    parts = [body.strip()] + [b.strip() for b in between] + [(question or "").strip()]
    return "\n\n".join(part for part in parts if part)


# ── parsing ────────────────────────────────────────────────────────────────


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise OutputInvalid(reason)


def _text(value: Any, where: str, *, allow_empty: bool = False) -> str:
    _require(isinstance(value, str), "%s must be a string" % where)
    stripped = value.strip()
    _require(allow_empty or bool(stripped), "%s must not be empty" % where)
    return stripped[:_MAX_ITEM_CHARS] if where != "body" else stripped


def _optional_text(value: Any, where: str) -> Optional[str]:
    if value is None:
        return None
    _require(isinstance(value, str), "%s must be a string or null" % where)
    stripped = value.strip()
    return stripped or None


def _list(value: Any, where: str) -> List[Any]:
    if value is None:
        return []
    _require(isinstance(value, list), "%s must be a list" % where)
    _require(len(value) <= _MAX_LIST_ITEMS, "%s has more than %d items" % (where, _MAX_LIST_ITEMS))
    return value


def _object(value: Any, where: str) -> Mapping[str, Any]:
    _require(isinstance(value, Mapping), "%s must be an object" % where)
    return value


def _member(enum_type, value: Any, where: str):
    member = parse_enum(enum_type, value)
    _require(member is not None, "%s: unknown value %r" % (where, value))
    return member


def _unique_strings(value: Any, where: str) -> Tuple[str, ...]:
    out: List[str] = []
    for index, item in enumerate(_list(value, where)):
        text = _text(item, "%s[%d]" % (where, index))
        if text not in out:
            out.append(text)
    return tuple(out)


def _check_evidence_source(index: int, category: EvidenceCategory, source: Optional[str]) -> None:
    """Section 6.2: ``reported`` is what someone else told the person, so its
    source is that someone. The person's own account is ``observed``,
    ``interpretation``, ``concern`` or ``unknown``."""
    if category is not EvidenceCategory.REPORTED:
        return
    cleaned = (source or "").strip().casefold()
    if not cleaned:
        raise OutputInvalid(
            "add_evidence[%d] is 'reported' with no source. 'reported' needs the person who told them "
            "as its source (for example manager, hr, coworker)." % index,
            rule_id=EVIDENCE_SOURCE_RULE,
        )
    if cleaned == _SELF_SOURCE:
        raise OutputInvalid(
            "add_evidence[%d] is 'reported' with source 'self'. 'reported' is only for what someone "
            "else told the person, with that person as the source (for example manager, hr, coworker). "
            "The person's own account is observed, interpretation, concern or unknown." % index,
            rule_id=EVIDENCE_SOURCE_RULE,
        )


def _parse_state_updates(raw: Any, intent_ids: Optional[frozenset] = None) -> StateUpdates:
    if raw is None:
        return StateUpdates()
    raw = _object(raw, "state_updates")

    evidence = []
    refs: List[str] = []
    for index, item in enumerate(_list(raw.get("add_evidence"), "add_evidence")):
        item = _object(item, "add_evidence[%d]" % index)
        ref = _optional_text(item.get("ref"), "add_evidence[%d].ref" % index)
        if ref is not None:
            _require(
                not _STORED_ID.match(ref),
                "add_evidence[%d].ref %r looks like a stored evidence id; use a ref such as n1" % (index, ref),
            )
            _require(ref not in refs, "add_evidence[%d].ref %r is used twice" % (index, ref))
            refs.append(ref)
        category = _member(EvidenceCategory, item.get("category"), "add_evidence[%d].category" % index)
        source = _optional_text(item.get("source"), "add_evidence[%d].source" % index)
        _check_evidence_source(index, category, source)
        evidence.append(
            EvidenceUpdate(
                text=_text(item.get("text"), "add_evidence[%d].text" % index),
                category=category,
                source=source,
                ref=ref,
            )
        )

    answered = _unique_strings(raw.get("answered_topics"), "answered_topics")
    if intent_ids is not None:
        unknown = [topic for topic in answered if topic not in intent_ids]
        _require(not unknown, "answered_topics must be question-intent ids; unknown: %s" % ", ".join(unknown))

    priorities = []
    for index, item in enumerate(_list(raw.get("add_priorities"), "add_priorities")):
        item = _object(item, "add_priorities[%d]" % index)
        sensitive = item.get("sensitive", False)
        _require(isinstance(sensitive, bool), "add_priorities[%d].sensitive must be a boolean" % index)
        priorities.append(
            PriorityUpdate(
                text=_text(item.get("text"), "add_priorities[%d].text" % index),
                sensitive=sensitive,
            )
        )

    manager = None
    if raw.get("manager_discussion") is not None:
        md = _object(raw["manager_discussion"], "manager_discussion")
        manager = ManagerDiscussionUpdate(
            status=_member(ManagerDiscussionStatus, md.get("status"), "manager_discussion.status"),
            summary=_optional_text(md.get("summary"), "manager_discussion.summary"),
        )

    hypotheses = []
    for index, item in enumerate(_list(raw.get("scenario_hypotheses"), "scenario_hypotheses")):
        item = _object(item, "scenario_hypotheses[%d]" % index)
        weight = item.get("weight")
        _require(
            isinstance(weight, (int, float)) and not isinstance(weight, bool) and 0 <= weight <= 1,
            "scenario_hypotheses[%d].weight must be a number in [0, 1]" % index,
        )
        hypotheses.append(
            HypothesisUpdate(
                scenario_id=_text(item.get("scenario_id"), "scenario_hypotheses[%d].scenario_id" % index),
                weight=float(weight),
            )
        )

    user_intent = None
    if raw.get("user_intent") is not None:
        user_intent = _member(UserIntent, raw["user_intent"], "user_intent")

    reflection_status = None
    if raw.get("reflection_status") is not None:
        reflection_status = _member(ReflectionStatus, raw["reflection_status"], "reflection_status")

    return StateUpdates(
        add_evidence=tuple(evidence),
        remove_evidence=_unique_strings(raw.get("remove_evidence"), "remove_evidence"),
        add_priorities=tuple(priorities),
        manager_discussion=manager,
        user_intent=user_intent,
        scenario_hypotheses=tuple(hypotheses),
        situation_tags=_unique_strings(raw.get("situation_tags"), "situation_tags"),
        answered_topics=answered,
        reflection_status=reflection_status,
    )


def _parse_moves(raw: Any) -> Tuple[Move, ...]:
    _require(isinstance(raw, list) and raw, "moves must be a non-empty list")
    moves: List[Move] = []
    for index, value in enumerate(raw):
        move = _member(Move, value, "moves[%d]" % index)
        if move not in moves:
            moves.append(move)
    _require(
        not (Move.ASK in moves and Move.CLOSE in moves),
        "moves may not combine ask with close (section 7.3)",
    )
    return tuple(moves)


def _parse_choices(raw: Any) -> Optional[Choices]:
    if raw is None:
        return None
    raw = _object(raw, "choices")
    multi = raw.get("multi", True)
    _require(isinstance(multi, bool), "choices.multi must be a boolean")
    options = _unique_strings(raw.get("options"), "choices.options")
    return Choices(
        prompt=_text(raw.get("prompt", ""), "choices.prompt", allow_empty=True),
        options=options,
        multi=multi,
    )


def _parse_claims(raw: Any) -> Tuple[Claim, ...]:
    claims = []
    for index, item in enumerate(_list(raw, "claims")):
        item = _object(item, "claims[%d]" % index)
        claims.append(
            Claim(
                text=_text(item.get("text"), "claims[%d].text" % index),
                evidence_ids=_unique_strings(item.get("evidence_ids"), "claims[%d].evidence_ids" % index),
                asserted_as=_member(ClaimAssertion, item.get("asserted_as"), "claims[%d].asserted_as" % index),
            )
        )
    return tuple(claims)


def parse_main_output(raw: Any, question_intents: Optional[Iterable[str]] = None) -> MainOutput:
    """Parse and structurally validate one main-call answer.

    *question_intents* (ids, or the config mapping keyed by id), when given,
    is the closed list ``answered_topics`` must come from. The service always
    gives it; without it any string is kept.

    Raises:
        OutputInvalid: the answer does not satisfy section 7.2; the message says
            which part.
    """
    raw = _object(raw, "output")
    moves = _parse_moves(raw.get("moves"))
    body = raw.get("body", "")
    _require(isinstance(body, str), "body must be a string")
    question = _optional_text(raw.get("question"), "question")
    _require(bool(body.strip()) or question is not None, "reply is empty (no body and no question)")
    choices = _parse_choices(raw.get("choices"))
    if Move.CHOICES in moves:
        _require(choices is not None and bool(choices.options), "a choices move needs options")
    else:
        _require(choices is None or not choices.options, "choices given without a choices move")
        choices = None

    intent_ids = frozenset(question_intents) if question_intents is not None else None
    return MainOutput(
        state_updates=_parse_state_updates(raw.get("state_updates"), intent_ids),
        moves=moves,
        body=body.strip(),
        question=question,
        question_intent=_optional_text(raw.get("question_intent"), "question_intent"),
        choices=choices,
        claims=_parse_claims(raw.get("claims")),
        activity_mention=_optional_text(raw.get("activity_mention"), "activity_mention"),
        question_intent_note=(
            _optional_text(raw.get("question_intent_note"), "question_intent_note") or ""
        )[:_MAX_ITEM_CHARS]
        or None,
    )

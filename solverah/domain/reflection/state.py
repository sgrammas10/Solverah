"""The session state document (spec section 6.1) and the pure merge into it.

The state is one JSON document per session, stored as JSONB and snapshotted on
every turn row. Every function here returns a NEW document and never mutates
its input, so a caller holding the previous snapshot still holds it.

Fields beyond section 6.1, each for a stated reason:

* ``evidence_seq`` -- the last evidence number handed out. Ids are never
  reused after a removal, so ``ev3`` in an old snapshot or a correction always
  means the same item.
* ``consecutive_asks`` -- section 8: logged per session, never capped in code.
* ``pending_choices`` -- the options of the last ``choices`` move, held for one
  turn only so an unselected option can be refused as evidence (6.1: "Unselected
  multi-select options are not facts and are not stored as evidence"). Cleared
  by the next update whatever it holds.
* ``turn`` -- the last turn applied.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple

from .output import StateUpdates
from .vocab import EntryId, Move, SafetyLevel, UserIntent

__all__ = [
    "STATE_VERSION",
    "STOP_REASON_USER",
    "apply_updates",
    "apply_updates_with_refs",
    "new_state",
    "record_safety",
]

STATE_VERSION = 1

#: ``stop_reason`` when the person asked to stop and the reply closed (C10).
STOP_REASON_USER = "user_stopped"


def new_state(session_id: str, entry_id: Optional[str]) -> Dict[str, Any]:
    """The state of a session before its first turn."""
    if entry_id is not None:
        entry_id = EntryId(entry_id).value
    return {
        "version": STATE_VERSION,
        "session_id": session_id,
        "entry_id": entry_id,
        "turn": 0,
        "scenario_hypotheses": [],
        "situation_tags": [],
        "evidence": [],
        "evidence_seq": 0,
        "priorities": [],
        "manager_discussion": {"status": "not_asked", "summary": None},
        "user_intent": None,
        "asked_intents": [],
        "answered_topics": [],
        "corrections": [],
        "reflection": {"status": "none"},
        "guidance_given": [],
        "activities_mentioned": [],
        "safety": {"level": SafetyLevel.S0.value, "categories": [], "resources_shown": []},
        "consecutive_asks": 0,
        "pending_choices": None,
        "stop_reason": None,
    }


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _append_unique(target: list, values: Iterable[str]) -> None:
    for value in values:
        if value not in target:
            target.append(value)


def _unselected_options(pending: Optional[Dict[str, Any]], user_text: Optional[str]) -> set:
    """The offered options the person's reply did not pick, normalised.

    An option counts as selected when its text appears in the reply. A person
    who types an answer of their own instead selects nothing, and then every
    option is unselected -- which is the conservative direction: an option that
    is wrongly refused as evidence can be said again; one wrongly stored becomes
    a "fact" the person never stated.
    """
    if not pending or not pending.get("options"):
        return set()
    said = _normalise(user_text or "")
    return {
        _normalise(option)
        for option in pending["options"]
        if _normalise(option) and _normalise(option) not in said
    }


def apply_updates(
    state: Dict[str, Any],
    updates: StateUpdates,
    turn: int,
    **reply_fields: Any,
) -> Dict[str, Any]:
    """:func:`apply_updates_with_refs` without the ref map: the new document."""
    return apply_updates_with_refs(state, updates, turn, **reply_fields)[0]


def apply_updates_with_refs(
    state: Dict[str, Any],
    updates: StateUpdates,
    turn: int,
    *,
    moves: Sequence[Move] = (),
    question_intent: Optional[str] = None,
    activity_mention: Optional[str] = None,
    offered_choices: Optional[Sequence[str]] = None,
    user_text: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Merge one turn's ``state_updates`` (and the reply's own fields) into *state*.

    Returns the new document and the ref map: each new evidence item's
    model-chosen ``ref`` -> the id it was stored under. A dropped item has no
    entry, so a claim citing it cites nothing (V3 fails it).

    * New evidence gets the next id (``ev1``, ``ev2``, ...) and the turn number.
      Evidence whose text is an offered-but-unselected choice is dropped.
    * ``remove_evidence`` takes the item out and records a correction (C6) with
      the removed text; an id that is not present is ignored.
    * ``scenario_hypotheses`` merge by id: a given weight replaces the old one,
      weight 0 drops the hypothesis, unmentioned ones stay (6.1: add or
      reweight, never restart). Kept sorted by weight, highest first.
    * ``situation_tags``, ``answered_topics`` and ``asked_intents`` are
      order-preserving sets. ``question_intent`` joins ``asked_intents``.
    * ``consecutive_asks`` counts consecutive turns with an ``ask`` move.
    * ``stop_reason`` is set when the person wants to stop and the reply closes,
      and cleared by any later turn that does not close.

    Args:
        state: The document before this turn. Not modified.
        updates: The parsed ``state_updates``.
        turn: This turn's number.
        moves: The reply's moves.
        question_intent: The reply's ``question_intent``.
        activity_mention: The reply's ``activity_mention``.
        offered_choices: The options this reply offers, held for the next turn.
        user_text: The person's message this turn, used to tell which of the
            previously offered options they selected.
    """
    new = copy.deepcopy(state)
    new["turn"] = turn

    rejected = _unselected_options(state.get("pending_choices"), user_text)
    new["pending_choices"] = (
        {"turn": turn, "options": list(offered_choices)} if offered_choices else None
    )

    seq = int(new.get("evidence_seq", 0))
    refs: Dict[str, str] = {}
    for item in updates.add_evidence:
        if _normalise(item.text) in rejected:
            continue
        seq += 1
        if item.ref:
            refs[item.ref] = "ev%d" % seq
        new["evidence"].append(
            {
                "id": "ev%d" % seq,
                "text": item.text,
                "category": item.category.value,
                # Spec 6.2: unknown has no source, whatever the model sent.
                "source": None if item.category.value == "unknown" else item.source,
                "turn": turn,
            }
        )
    new["evidence_seq"] = seq

    for evidence_id in updates.remove_evidence:
        kept = [e for e in new["evidence"] if e["id"] != evidence_id]
        if len(kept) == len(new["evidence"]):
            continue
        removed = next(e for e in new["evidence"] if e["id"] == evidence_id)
        new["evidence"] = kept
        new["corrections"].append({"turn": turn, "removed": evidence_id, "note": removed["text"]})

    for priority in updates.add_priorities:
        new["priorities"].append(
            {"text": priority.text, "sensitive": priority.sensitive, "turn": turn}
        )

    if updates.manager_discussion is not None:
        new["manager_discussion"] = {
            "status": updates.manager_discussion.status.value,
            "summary": updates.manager_discussion.summary,
        }

    if updates.user_intent is not None:
        new["user_intent"] = updates.user_intent.value

    if updates.scenario_hypotheses:
        weights = {h["scenario_id"]: h["weight"] for h in new["scenario_hypotheses"]}
        for hypothesis in updates.scenario_hypotheses:
            if hypothesis.weight <= 0:
                weights.pop(hypothesis.scenario_id, None)
            else:
                weights[hypothesis.scenario_id] = hypothesis.weight
        new["scenario_hypotheses"] = [
            {"scenario_id": scenario_id, "weight": weight}
            for scenario_id, weight in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    _append_unique(new["situation_tags"], updates.situation_tags)
    _append_unique(new["answered_topics"], updates.answered_topics)
    if question_intent:
        _append_unique(new["asked_intents"], [question_intent])

    if updates.reflection_status is not None:
        new["reflection"] = {"status": updates.reflection_status.value}

    move_values = {Move(m).value for m in moves}
    if Move.GUIDE.value in move_values:
        new["guidance_given"].append({"turn": turn, "summary": None})
    if activity_mention:
        _append_unique(new["activities_mentioned"], [activity_mention])

    new["consecutive_asks"] = (
        int(new.get("consecutive_asks", 0)) + 1 if Move.ASK.value in move_values else 0
    )

    if Move.CLOSE.value in move_values and new.get("user_intent") == UserIntent.WANTS_STOP.value:
        new["stop_reason"] = STOP_REASON_USER
    elif Move.CLOSE.value not in move_values:
        new["stop_reason"] = None

    return new, refs


def record_safety(
    state: Dict[str, Any],
    level: SafetyLevel,
    categories: Sequence[str],
    resources_shown: Sequence[str] = (),
) -> Dict[str, Any]:
    """Record this turn's safety level and any resource blocks just shown.

    The level is re-checked every message (13.2), so it is replaced, not
    ratcheted. ``resources_shown`` only grows: a block is shown once per
    category per conversation (13.3).
    """
    new = copy.deepcopy(state)
    safety = new.setdefault("safety", {"level": SafetyLevel.S0.value, "categories": [], "resources_shown": []})
    safety["level"] = SafetyLevel(level).value
    safety["categories"] = list(categories)
    shown = list(safety.get("resources_shown", []))
    _append_unique(shown, resources_shown)
    safety["resources_shown"] = shown
    return new

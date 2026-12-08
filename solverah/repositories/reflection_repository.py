"""Queries against ``reflection_sessions`` and ``reflection_turns`` (Reflection Engine).

**The only module that touches these two tables.** It is the engine's
sanctioned access path -- the role the D-01 guard (``tests/test_employer_visibility.py``)
gives ``assessment_store`` -- so a conversation can be reached from nowhere
else, and in particular from no employer-facing route.

Every read is scoped to the owning user: there is no "get session by id"
without a user id, so a session id from one account cannot be read by another.
Nothing here commits except :func:`commit`; the service owns the transaction
boundary, as everywhere else in this package.
"""

from __future__ import annotations

import datetime
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, func, select

from model import ReflectionSession, ReflectionTurn, db

__all__ = [
    "commit",
    "count_user_turns_since",
    "create_session",
    "delete_for_user",
    "export_for_user",
    "first_user_turn",
    "get_session_for_user",
    "last_turn_number",
    "list_turns",
    "record_turn",
    "rollback",
]


def _as_uuid(session_id: Any) -> Optional[uuid.UUID]:
    if isinstance(session_id, uuid.UUID):
        return session_id
    try:
        return uuid.UUID(str(session_id))
    except (TypeError, ValueError):
        return None


def create_session(user_id: int, entry_id: Optional[str]) -> ReflectionSession:
    """Insert a session with an empty state and return it with its id assigned (flushed)."""
    session = ReflectionSession(user_id=user_id, entry_id=entry_id, state={})
    db.session.add(session)
    db.session.flush()
    return session


def get_session_for_user(session_id: Any, user_id: int) -> Optional[ReflectionSession]:
    """The session, only if it belongs to *user_id*; ``None`` otherwise."""
    key = _as_uuid(session_id)
    if key is None:
        return None
    return db.session.scalars(
        select(ReflectionSession).where(
            ReflectionSession.id == key, ReflectionSession.user_id == user_id
        )
    ).one_or_none()


def last_turn_number(session_id: uuid.UUID) -> Optional[int]:
    """The highest turn number recorded for the session, or ``None`` for none."""
    return db.session.scalar(
        select(func.max(ReflectionTurn.turn_number)).where(ReflectionTurn.session_id == session_id)
    )


def list_turns(session_id: uuid.UUID, limit: Optional[int] = None) -> List[ReflectionTurn]:
    """The session's turns in order; with *limit*, only the most recent *limit*."""
    statement = select(ReflectionTurn).where(ReflectionTurn.session_id == session_id)
    if limit is None:
        return list(db.session.scalars(statement.order_by(ReflectionTurn.turn_number)))
    recent = list(
        db.session.scalars(statement.order_by(ReflectionTurn.turn_number.desc()).limit(limit))
    )
    return list(reversed(recent))


def first_user_turn(session_id: uuid.UUID) -> Optional[Tuple[int, str]]:
    """``(turn_number, user_text)`` of the session's first turn with text, or ``None``."""
    row = db.session.execute(
        select(ReflectionTurn.turn_number, ReflectionTurn.user_text)
        .where(ReflectionTurn.session_id == session_id, ReflectionTurn.user_text.is_not(None))
        .order_by(ReflectionTurn.turn_number)
        .limit(1)
    ).first()
    return (row[0], row[1]) if row is not None else None


def count_user_turns_since(user_id: int, since: datetime.datetime) -> int:
    """Model-backed turns (turn number above 0) *user_id* took at or after *since*.

    The daily cap's count. Label-only openers (turn 0) make no model call and
    are not counted.
    """
    return int(
        db.session.scalar(
            select(func.count(ReflectionTurn.id))
            .join(ReflectionSession, ReflectionSession.id == ReflectionTurn.session_id)
            .where(
                ReflectionSession.user_id == user_id,
                ReflectionTurn.turn_number > 0,
                ReflectionTurn.created_at >= since,
            )
        )
        or 0
    )


def record_turn(
    session: ReflectionSession,
    *,
    turn_number: int,
    user_text: Optional[str],
    reply: str,
    state: Dict[str, Any],
    moves: Sequence[str] = (),
    question_intent: Optional[str] = None,
    validator_results: Sequence[Dict[str, Any]] = (),
    safety_level: Optional[str] = None,
    safety_categories: Sequence[str] = (),
    safety_basis: Optional[str] = None,
    safety_check_failed: bool = False,
    model_name: Optional[str] = None,
    latency_ms: Optional[int] = None,
    consecutive_asks: int = 0,
    fallback_used: bool = False,
    calls: Sequence[Dict[str, Any]] = (),
    cost_usd: Optional[Decimal] = None,
) -> ReflectionTurn:
    """Append one turn and make *state* the session's current state. Flushes.

    The flush is what surfaces a lost race on ``uq_reflection_turns_session_turn``
    as an ``IntegrityError`` here, inside the service's ``try``, rather than at
    commit.
    """
    turn = ReflectionTurn(
        session_id=session.id,
        turn_number=turn_number,
        user_text=user_text,
        reply=reply,
        state_snapshot=state,
        moves=list(moves),
        question_intent=question_intent,
        validator_results=list(validator_results),
        safety_level=safety_level,
        safety_categories=list(safety_categories),
        safety_basis=safety_basis,
        safety_check_failed=safety_check_failed,
        model_name=model_name,
        latency_ms=latency_ms,
        consecutive_asks=consecutive_asks,
        fallback_used=fallback_used,
        calls=list(calls),
        cost_usd=cost_usd,
    )
    db.session.add(turn)
    session.state = state
    session.stop_reason = state.get("stop_reason")
    db.session.flush()
    return turn


def delete_for_user(user_id: int) -> int:
    """Delete every session of *user_id* (turns cascade). Returns sessions deleted.

    For account deletion: the text is destroyed, never retained (D-7b).
    Does not commit.
    """
    session_ids = select(ReflectionSession.id).where(ReflectionSession.user_id == user_id)
    db.session.execute(delete(ReflectionTurn).where(ReflectionTurn.session_id.in_(session_ids)))
    result = db.session.execute(delete(ReflectionSession).where(ReflectionSession.user_id == user_id))
    return result.rowcount or 0


def export_for_user(user_id: int) -> List[Dict[str, Any]]:
    """Every session of *user_id* with its turns, as plain data, for ``/me/export``.

    Exports what the person said and was shown. The internal state, validator
    results and cost lines are engine bookkeeping, not the person's data, and
    the evidence labels in the state are internal by rule (G3).
    """
    sessions = db.session.scalars(
        select(ReflectionSession)
        .where(ReflectionSession.user_id == user_id)
        .order_by(ReflectionSession.created_at)
    )
    out = []
    for session in sessions:
        out.append(
            {
                "id": str(session.id),
                "entry_id": session.entry_id,
                "created_at": session.created_at.isoformat() if session.created_at else None,
                "turns": [
                    {
                        "turn_number": turn.turn_number,
                        "user_text": turn.user_text,
                        "reply": turn.reply,
                        "created_at": turn.created_at.isoformat() if turn.created_at else None,
                    }
                    for turn in list_turns(session.id)
                ],
            }
        )
    return out


def commit() -> None:
    db.session.commit()


def rollback() -> None:
    db.session.rollback()

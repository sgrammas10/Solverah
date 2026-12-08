"""Reflection Engine routes: Guided Entry conversations.

``POST /reflection/sessions`` and ``POST /reflection/sessions/{session_id}/turns``.
HTTP only -- the turn loop is ``solverah/services/reflection_service.py``.

Behind ``SOLVERAH_REFLECTION_ENABLED`` (default off, off in production until the
spec section 18 launch gate). Off means 404 for a well-formed request, before
authentication, so the feature reads as absent. A malformed body still gets the
enforced-schema 422 first: ``solverah.validation`` runs before any view code,
and the schema is published in ``docs/openapi.json`` regardless.
"""

from __future__ import annotations

import functools

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from solverah.errors import ApiError, NotFoundError
from solverah.extensions import limiter
from solverah.infra.llm import LLMProviderUnavailable
from solverah.openapi import document
from solverah.repositories import user_repository
from solverah.schemas import PROBLEM_RESPONSE_MODEL
from solverah.schemas.reflection import (
    ReflectionMessageRequest,
    ReflectionMessageResponse,
    ReflectionStartRequest,
    ReflectionStartResponse,
)
from solverah.services import reflection_service

__all__ = ["reflection_bp"]

reflection_bp = Blueprint("reflection", __name__)

_AUTHENTICATED_WRITE = ["accessTokenCookie", "csrfHeader"]

#: One bucket for both routes: each is the door to the same provider spend (a
#: turn makes up to two main calls and two safety calls). Shaped like the agent
#: chat's "30 per minute" -- far above a person typing -- with the day cap
#: restated, because naming a per-minute limit alone would drop the global one.
#: ASSUMPTION (wave 1): 500 per day.
REFLECTION_LIMIT = "30 per minute;500 per day"
_SCOPE_REFLECTION = "reflection:turns"


class ReflectionUnavailableError(ApiError):
    """No model provider is configured. Nothing was written or spent."""

    status = 503
    title = "Reflection unavailable"
    code = "provider_unavailable"


def _enabled_or_404(view):
    """404 unless the feature switch is on. Runs before ``@jwt_required()``."""

    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        if not reflection_service.reflection_enabled():
            raise NotFoundError()
        return view(*args, **kwargs)

    return wrapper


def _current_user_id() -> int:
    user = user_repository.find_by_email(get_jwt_identity())
    if user is None:
        raise NotFoundError(detail="User not found")
    return user.id


def _body() -> dict:
    return request.get_json(silent=True) or {}


_ERRORS = {
    404: PROBLEM_RESPONSE_MODEL,
    409: PROBLEM_RESPONSE_MODEL,
    422: PROBLEM_RESPONSE_MODEL,
    429: PROBLEM_RESPONSE_MODEL,
    503: PROBLEM_RESPONSE_MODEL,
}

#: The load caps (wave 2), named in both routes' descriptions.
_CAPS_DOC = (
    "429 (`reflection_daily_limit`) once today's (UTC) model-backed turns are "
    "used up, and 503 (`reflection_busy`) when this worker is already answering "
    "its maximum number of turns; both are answered before anything is written "
    "or spent. The route's own rate limit also answers 429 (`rate_limited`)."
)


@document(
    "Start a Guided Entry conversation",
    tags=["reflection"],
    request=ReflectionStartRequest,
    responses={201: ReflectionStartResponse, **_ERRORS},
    security=_AUTHENTICATED_WRITE,
    enforce=True,
    description=(
        "Opens a conversation from an entry, from typed text, or both. With "
        "`first_text`, the text is answered as turn 1. With only `entry_id`, the "
        "entry's opener is returned as turn 0.\n\n"
        "404 while the feature is switched off. 503 (`provider_unavailable`) when "
        "no model provider is configured; nothing is written. With `first_text`: "
        + _CAPS_DOC
    ),
)
@reflection_bp.route("/reflection/sessions", methods=["POST"])
@limiter.shared_limit(REFLECTION_LIMIT, scope=_SCOPE_REFLECTION)
@_enabled_or_404
@jwt_required()
def post_reflection_session():
    """POST /reflection/sessions - open a conversation."""
    body = _body()
    try:
        result = reflection_service.start_session(
            _current_user_id(), body.get("entry_id"), body.get("first_text")
        )
    except LLMProviderUnavailable as exc:
        # A 5xx ApiError is logged at ERROR by the handler (solverah/errors.py).
        raise ReflectionUnavailableError() from exc
    return jsonify(result), 201


@document(
    "Send a message in a Guided Entry conversation",
    tags=["reflection"],
    request=ReflectionMessageRequest,
    responses={200: ReflectionMessageResponse, **_ERRORS},
    security=_AUTHENTICATED_WRITE,
    enforce=True,
    description=(
        "Answers one message. `crisis` is true when the reply is the fixed crisis "
        "text; the conversation stays open. 404 if the conversation does not "
        "exist or belongs to someone else -- the two are indistinguishable. 409 "
        "(`turn_in_progress`) if another message in the same conversation is "
        "still being answered. "
        + _CAPS_DOC
    ),
)
@reflection_bp.route("/reflection/sessions/<uuid:session_id>/turns", methods=["POST"])
@limiter.shared_limit(REFLECTION_LIMIT, scope=_SCOPE_REFLECTION)
@_enabled_or_404
@jwt_required()
def post_reflection_turn(session_id):
    """POST /reflection/sessions/{session_id}/turns - answer one message."""
    try:
        result = reflection_service.take_turn(_current_user_id(), session_id, _body().get("text"))
    except LLMProviderUnavailable as exc:
        # A 5xx ApiError is logged at ERROR by the handler (solverah/errors.py).
        raise ReflectionUnavailableError() from exc
    return jsonify(result), 200

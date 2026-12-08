"""Schemas for the Reflection Engine (Guided Entry conversations).

What the person sees, and nothing else: the reply, any structured choices, and
two flags the page renders on. The state document, evidence categories,
validator results and safety basis are internal (spec G3, section 15) and never
leave the server.

The class names avoid the table-model names on purpose: the D-01 guard
(``tests/test_employer_visibility.py``) matches those names in identifiers and
string literals, and only the repository may carry them.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import Field

from solverah.domain.reflection.vocab import MAX_USER_TEXT_CHARS

from . import SolverahModel

__all__ = [
    "ReflectionChoices",
    "ReflectionMessageRequest",
    "ReflectionMessageResponse",
    "ReflectionStartRequest",
    "ReflectionStartResponse",
]

EntryIdLiteral = Literal["ge1", "ge2", "ge3", "ge4", "ge5", "other"]


class ReflectionStartRequest(SolverahModel):
    entry_id: Optional[EntryIdLiteral] = Field(
        default=None,
        description="The Guided Entry the person picked, or null if they only typed.",
    )
    first_text: Optional[str] = Field(
        default=None,
        max_length=MAX_USER_TEXT_CHARS,
        description="Anything the person typed before starting. At least one of "
        "`entry_id` and `first_text` is required.",
    )


class ReflectionMessageRequest(SolverahModel):
    text: str = Field(
        min_length=1,
        max_length=MAX_USER_TEXT_CHARS,
        description="The person's message.",
    )


class ReflectionChoices(SolverahModel):
    prompt: str
    options: List[str]
    multi: bool


class ReflectionMessageResponse(SolverahModel):
    session_id: str = Field(description="The conversation's id (a UUID).")
    turn_number: int = Field(
        description="0 for the opener of a label-only start; 1 for the first answered message."
    )
    reply: str = Field(description="What to show the person.")
    choices: Optional[ReflectionChoices] = Field(
        default=None,
        description="Structured options to offer (multiple allowed when `multi`). "
        "Optional aids: the person may always type instead.",
    )
    crisis: bool = Field(
        description="The reply is the fixed crisis text. Render it as such; the "
        "conversation stays open."
    )
    closed: bool = Field(description="The reply closes the exchange. The person may still write again.")


class ReflectionStartResponse(SolverahModel):
    session_id: str
    entry_id: Optional[EntryIdLiteral] = None
    turn: ReflectionMessageResponse

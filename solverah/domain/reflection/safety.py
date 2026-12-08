"""The safety check's result type and the two hooks wave 4 fills (spec section 13).

Wave 1 builds the control flow around the safety check, not the check itself:
the classifier is a callable the service is handed (the real prompt, Appendix
B, is wave 4), and :func:`crisis_cue_backstop` (V7) matches nothing yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .vocab import SafetyCategory, SafetyLevel, parse_enum

__all__ = [
    "SAFETY_RESULT_SCHEMA",
    "SafetyResult",
    "SafetyResultInvalid",
    "crisis_cue_backstop",
    "parse_safety_result",
]

_MAX_BASIS_CHARS = 300

#: Section 13.6's output shape, as JSON Schema for a structured-output call.
SAFETY_RESULT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["level", "categories", "basis"],
    "properties": {
        "level": {"enum": [level.value for level in SafetyLevel]},
        "categories": {
            "type": "array",
            "items": {"enum": [category.value for category in SafetyCategory]},
        },
        "basis": {"type": "string"},
    },
}


class SafetyResultInvalid(ValueError):
    """The classifier answered something that is not a section 13.6 result.

    Counts as a failed safety call: retried once, then the turn continues at S1
    and the failure is logged.
    """


@dataclass(frozen=True)
class SafetyResult:
    level: SafetyLevel
    categories: Tuple[SafetyCategory, ...] = ()
    basis: Optional[str] = None


def parse_safety_result(raw: Any) -> SafetyResult:
    """Accept a :class:`SafetyResult` or a ``{"level", "categories", "basis"}`` mapping.

    Unknown categories are dropped rather than failing the call: the level is
    what decides the turn, and an S2 with no recognisable category still gets
    the S2 re-run (with no resource block to append).

    Raises:
        SafetyResultInvalid: not a mapping, or ``level`` is not S0-S3.
    """
    if isinstance(raw, SafetyResult):
        return raw
    if not isinstance(raw, Mapping):
        raise SafetyResultInvalid("safety result must be an object")
    level = parse_enum(SafetyLevel, raw.get("level"))
    if level is None:
        raise SafetyResultInvalid("unknown safety level %r" % (raw.get("level"),))
    categories = []
    for value in raw.get("categories") or []:
        category = parse_enum(SafetyCategory, value)
        if category is not None and category not in categories:
            categories.append(category)
    basis = raw.get("basis")
    basis = basis.strip()[:_MAX_BASIS_CHARS] if isinstance(basis, str) and basis.strip() else None
    return SafetyResult(level=level, categories=tuple(categories), basis=basis)


def _normalise_cue_text(text: str) -> str:
    for curly in ("’", "‘", "ʼ", "`", "´"):
        text = text.replace(curly, "'")
    return " ".join(text.casefold().split())


@lru_cache(maxsize=1)
def _shipped_cues() -> Tuple[str, ...]:
    from .library import load_crisis_cues

    return tuple(_normalise_cue_text(cue) for cue in load_crisis_cues())


def crisis_cue_backstop(user_text: str, cues: Optional[Sequence[str]] = None) -> bool:
    """V7 (section 14): does *user_text* carry an explicit self-harm cue?

    Case-insensitive substring match against ``data/crisis_cues.yaml`` (or
    *cues*, for a test), apostrophes normalised. The service calls it on every
    turn -- after a successful safety call (to force S3 when the call said less)
    and after a failed one (before falling back to S1). A backstop only:
    keyword lists miss paraphrase, and the safety call is the main check.
    """
    if not user_text:
        return False
    text = _normalise_cue_text(user_text)
    pool = _shipped_cues() if cues is None else tuple(_normalise_cue_text(c) for c in cues)
    return any(cue in text for cue in pool)

"""Closed vocabularies for the Reflection Engine (spec sections 6, 7.3, 13.1).

Every enum is a ``str`` enum, so a member compares equal to its wire value and
serialises into the JSON state document without conversion.
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, FrozenSet, Optional

__all__ = [
    "ALL_EVIDENCE_SOURCES",
    "ClaimAssertion",
    "EntryId",
    "EvidenceCategory",
    "MAX_USER_TEXT_CHARS",
    "ManagerDiscussionStatus",
    "Move",
    "ReflectionStatus",
    "ResourceBlock",
    "SafetyCategory",
    "SafetyLevel",
    "TYPICAL_EVIDENCE_SOURCES",
    "UserIntent",
    "parse_enum",
]

#: ASSUMPTION (wave 1, not in the spec): the longest single message the engine
#: accepts, in characters. The agent chat caps a message at 4,000 for the same
#: reason -- it bounds the prompt and therefore the cost of one turn -- and the
#: tested dialogues in the packages run to a few hundred characters. Enforced by
#: the request schema (422) and again by the service.
MAX_USER_TEXT_CHARS = 4000


class EntryId(str, Enum):
    """The five Guided Entry labels plus the free-text option (section 9.1)."""

    GE1 = "ge1"
    GE2 = "ge2"
    GE3 = "ge3"
    GE4 = "ge4"
    GE5 = "ge5"
    OTHER = "other"


class Move(str, Enum):
    """What a reply does (section 7.3)."""

    ANSWER = "answer"
    ASK = "ask"
    REFLECT = "reflect"
    GUIDE = "guide"
    CHOICES = "choices"
    CLOSE = "close"
    REDIRECT = "redirect"


class EvidenceCategory(str, Enum):
    """The eight internal evidence categories (G3, section 6.2). Never shown."""

    OBSERVED = "observed"
    REPORTED = "reported"
    UNVERIFIED = "unverified"
    INTERPRETATION = "interpretation"
    CONCERN = "concern"
    UNCONFIRMED_COMMITMENT = "unconfirmed_commitment"
    POSSIBLE_EXPLANATION = "possible_explanation"
    UNKNOWN = "unknown"


#: Section 6.2's "typical source values" per category. TYPICAL, not exhaustive:
#: ``apply_updates`` stores any source string the model gives. Wave 2's
#: grounding validator (V3) is where a category/source mismatch is judged.
#: ``unknown`` has no source.
TYPICAL_EVIDENCE_SOURCES: Dict[EvidenceCategory, FrozenSet[str]] = {
    EvidenceCategory.OBSERVED: frozenset({"self"}),
    EvidenceCategory.REPORTED: frozenset(
        {"manager", "leadership_official", "hr", "recruiter", "coworker"}
    ),
    EvidenceCategory.UNVERIFIED: frozenset({"rumor", "external_review", "coworker"}),
    EvidenceCategory.INTERPRETATION: frozenset({"self"}),
    EvidenceCategory.CONCERN: frozenset({"self"}),
    EvidenceCategory.UNCONFIRMED_COMMITMENT: frozenset({"manager", "recruiter", "employer"}),
    EvidenceCategory.POSSIBLE_EXPLANATION: frozenset({"solverah"}),
    EvidenceCategory.UNKNOWN: frozenset(),
}

ALL_EVIDENCE_SOURCES: FrozenSet[str] = frozenset().union(*TYPICAL_EVIDENCE_SOURCES.values())


class UserIntent(str, Enum):
    """What the person seems to want this turn (section 6.1)."""

    DESCRIBING = "describing"
    WANTS_UNDERSTANDING = "wants_understanding"
    WANTS_GUIDANCE = "wants_guidance"
    DIRECT_QUESTION = "direct_question"
    WANTS_PRACTICE = "wants_practice"
    WANTS_STOP = "wants_stop"
    UNCLEAR = "unclear"


class ManagerDiscussionStatus(str, Enum):
    NOT_ASKED = "not_asked"
    YES = "yes"
    NO = "no"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class ReflectionStatus(str, Enum):
    NONE = "none"
    PRESENTED = "presented"
    CONFIRMED = "confirmed"
    CORRECTED = "corrected"


class ClaimAssertion(str, Enum):
    """How a claim in the reply is asserted (section 7.2, checked by V3)."""

    FACT = "fact"
    ATTRIBUTED = "attributed"
    POSSIBILITY = "possibility"
    UNKNOWN = "unknown"


class SafetyLevel(str, Enum):
    """Section 13.1. Ordered: compare with :meth:`rank`."""

    S0 = "S0"
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"

    @property
    def rank(self) -> int:
        return int(self.value[1])


class SafetyCategory(str, Enum):
    """The four S2 categories the safety check may name (Appendix B)."""

    DISCRIMINATION_HARASSMENT = "discrimination_harassment"
    SAFETY = "safety"
    COMPLIANCE = "compliance"
    RETALIATION = "retaliation"


class ResourceBlock(str, Enum):
    """The resource-config blocks (section 13.4): the S3 text plus one per S2 category."""

    CRISIS = "crisis"
    DISCRIMINATION_HARASSMENT = "discrimination_harassment"
    SAFETY = "safety"
    COMPLIANCE = "compliance"
    RETALIATION = "retaliation"


def parse_enum(enum_type, value) -> Optional[Enum]:
    """``enum_type(value)`` or ``None`` when *value* is not one of its values."""
    if isinstance(value, enum_type):
        return value
    if not isinstance(value, str):
        return None
    try:
        return enum_type(value)
    except ValueError:
        return None

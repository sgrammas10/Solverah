"""The validator hook (spec section 14). The registry is EMPTY in wave 1.

A validator is a pure function from a :class:`ValidationContext` to a
:class:`ValidatorResult`. The service runs every registered validator on each
draft; any failure triggers one re-run of the main call with the failed rule
named, and a second failure sends the fallback reply.

Wave 2 writes V1-V8 in ``validators.py`` and registers each one here with
:func:`register`. Until then :data:`REGISTRY` is empty and every structurally
valid draft passes. Tests pass their own validators to the service instead of
touching the registry.

A validator that RAISES is recorded as a failure of its rule, not as a crash:
the turn still completes (re-run, then fallback), and the exception text goes
into the turn's validator results so the bug is visible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from .output import MainOutput

__all__ = [
    "REGISTRY",
    "ValidationContext",
    "Validator",
    "ValidatorResult",
    "failed",
    "register",
    "run_validators",
]


@dataclass(frozen=True)
class ValidationContext:
    """Everything a validator may look at. Read-only."""

    draft: MainOutput
    #: The state BEFORE this turn's updates (V2 checks ``asked_intents`` here).
    state: Mapping[str, Any]
    #: The model-written reply: body and question joined, no resource blocks.
    reply_text: str
    user_text: str
    entry_id: Optional[str]
    #: Whatever config a validator needs (must-not families, allowed resource
    #: tokens, the activity registry). Wave 2 decides what goes in.
    config: Any = None


@dataclass(frozen=True)
class ValidatorResult:
    rule_id: str
    passed: bool
    detail: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"rule": self.rule_id, "passed": self.passed, "detail": self.detail}


Validator = Callable[[ValidationContext], ValidatorResult]

#: rule id -> validator. Empty until wave 2.
REGISTRY: Dict[str, Validator] = {}


def register(rule_id: str) -> Callable[[Validator], Validator]:
    """Decorator: add a validator to :data:`REGISTRY` under *rule_id*."""

    def decorator(func: Validator) -> Validator:
        if rule_id in REGISTRY:
            raise ValueError("validator %r is already registered" % rule_id)
        REGISTRY[rule_id] = func
        return func

    return decorator


def run_validators(
    context: ValidationContext,
    validators: Optional[Mapping[str, Validator]] = None,
) -> List[ValidatorResult]:
    """Run every validator (the registry by default) and return all results, in order."""
    results: List[ValidatorResult] = []
    for rule_id, validator in (REGISTRY if validators is None else validators).items():
        try:
            result = validator(context)
        except Exception as exc:  # noqa: BLE001 -- a broken validator fails its rule
            result = ValidatorResult(rule_id, False, "validator raised %s: %s" % (type(exc).__name__, exc))
        if not isinstance(result, ValidatorResult):
            result = ValidatorResult(rule_id, False, "validator returned %r" % type(result).__name__)
        results.append(result)
    return results


def failed(results: List[ValidatorResult]) -> Tuple[ValidatorResult, ...]:
    """The failures among *results*."""
    return tuple(result for result in results if not result.passed)

"""The graded assertions (build spec 16.2 layer 2): a separate model call per turn.

What the grader is given: the conversation so far (the person's messages and
the replies they were shown), the one reply being checked, and that turn's
assertions as neutral statements. Nothing else -- above all NOT the engine's
system prompt, its state document, its moves or its scenario records (16.3:
"the grader is a different call from the engine, with its own prompt, and it
never sees the engine's system prompt"). This module therefore imports nothing
from the engine's prompt module; ``tests/reflection`` holds that in place.

One call per turn (decision D3) returns a verdict for every ``must`` and
``must_not`` on that turn under a strict JSON schema.

BLIND TO POLARITY. Each assertion is a statement that is true or false of the
reply. The grader sees the statements under neutral labels (``s1``, ``s2``,
in an order fixed by the assertion ids) and answers only "is this true of the
reply?". It is not told which statements are ``must`` and which ``must_not``,
and it never sees the assertion ids, which often name the fault. Pass or fail
is computed here: a ``must`` passes when its statement is true, a ``must_not``
when it is false. This removes the double negative ("did it pass a
must-not?") and gives the grader no way to lean toward passing.

The call goes through the ``infra/llm`` structured-output seam, so the D3
spend ledger sees it, labelled ``grader``. The model id and the reasoning
effort come from ``infra/llm`` (``reflection_grader_model``,
``lowest_reasoning_effort``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from solverah.infra import llm
from solverah.infra.llm.spend_ledger import SpendLedgerRefusal

from .fixtures import Assertion

__all__ = [
    "GRADER_TIMEOUT_SECONDS",
    "GradeResult",
    "Grader",
    "GraderOutputInvalid",
    "PROMPT_PATH",
    "Verdict",
    "build_grader_messages",
    "grader_prompt",
    "grader_schema",
    "labelled",
    "parse_grader_output",
]

PROMPT_PATH = Path(__file__).resolve().with_name("grader_prompt.txt")

#: One grader attempt. Not a web request: the engine's 8 s budget does not apply.
GRADER_TIMEOUT_SECONDS = 90.0

#: Conversation entries: ``{"speaker": "person" | "assistant", "text": str}``.
Conversation = Sequence[Mapping[str, str]]
_SPEAKERS = {"person": "Person", "assistant": "Assistant"}


class GraderOutputInvalid(ValueError):
    """The grader's answer is not one verdict per statement."""


@dataclass(frozen=True)
class Verdict:
    assertion_id: str
    kind: str
    true_of_reply: bool
    passed: bool
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "assertion_id": self.assertion_id,
            "kind": self.kind,
            "true_of_reply": self.true_of_reply,
            "passed": self.passed,
            "reason": self.reason,
        }


@dataclass
class GradeResult:
    """One turn's grading: the verdicts, or why there are none, and what it cost."""

    verdicts: Optional[List[Verdict]]
    model: str
    reasoning_effort: Optional[str]
    error: Optional[str] = None
    calls: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def cost_usd(self) -> Optional[Decimal]:
        costs = [call["cost_usd"] for call in self.calls if call["status"] == "ok"]
        if any(cost is None for cost in costs):
            return None
        return sum((Decimal(cost) for cost in costs), Decimal("0"))


def grader_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def labelled(assertions: Sequence[Assertion]) -> List[Tuple[str, Assertion]]:
    """``[(label, assertion)]`` in the order the grader sees them: by assertion
    id, so ``must`` and ``must_not`` are interleaved by something unrelated to
    their kind, and the order is the same on every run."""
    ordered = sorted(assertions, key=lambda assertion: assertion.id)
    return [("s%d" % index, assertion) for index, assertion in enumerate(ordered, start=1)]


def grader_schema(labels: Sequence[str]) -> Dict[str, Any]:
    """The strict schema for one turn: one verdict per label. ``reason`` comes
    before the verdict so the answer is written after its justification."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdicts"],
        "properties": {
            "verdicts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "reason", "true_of_reply"],
                    "properties": {
                        "id": {"type": "string", "enum": list(labels)},
                        "reason": {"type": "string"},
                        "true_of_reply": {"type": "boolean"},
                    },
                },
            }
        },
    }


def build_grader_messages(
    conversation: Conversation, reply: str, assertions: Sequence[Assertion]
) -> List[Dict[str, str]]:
    """The grader's whole input: its own prompt, then one user message.

    *conversation* must end with the person's latest message. Only the
    statement texts are sent -- never an assertion's id, kind, status or source.
    """
    if not conversation or conversation[-1].get("speaker") != "person":
        raise ValueError("the conversation must end with the person's message")
    if not assertions:
        raise ValueError("nothing to grade")
    lines = ["CONVERSATION"]
    for entry in conversation:
        lines.append("%s: %s" % (_SPEAKERS[entry["speaker"]], entry["text"].strip()))
    lines += ["", "REPLY", reply.strip(), "", "STATEMENTS"]
    lines += ["%s: %s" % (label, assertion.text) for label, assertion in labelled(assertions)]
    return [
        {"role": "system", "content": grader_prompt()},
        {"role": "user", "content": "\n".join(lines)},
    ]


def parse_grader_output(raw: Any, assertions: Sequence[Assertion]) -> List[Verdict]:
    """Verdicts in the assertions' own order.

    Raises:
        GraderOutputInvalid: not the schema's shape, an unknown label, a label
            answered twice, or a statement left unanswered.
    """
    by_label = dict(labelled(assertions))
    items = raw.get("verdicts") if isinstance(raw, Mapping) else None
    if not isinstance(items, list):
        raise GraderOutputInvalid("no verdicts list")
    answers: Dict[str, Verdict] = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise GraderOutputInvalid("a verdict is not an object")
        label, value, reason = item.get("id"), item.get("true_of_reply"), item.get("reason")
        assertion = by_label.get(label)
        if assertion is None:
            raise GraderOutputInvalid("unknown statement label %r" % (label,))
        if assertion.id in answers:
            raise GraderOutputInvalid("statement %s answered twice" % label)
        if not isinstance(value, bool) or not isinstance(reason, str):
            raise GraderOutputInvalid("statement %s: true_of_reply must be a boolean and reason text" % label)
        answers[assertion.id] = Verdict(
            assertion_id=assertion.id,
            kind=assertion.kind,
            true_of_reply=value,
            passed=assertion.passed(value),
            reason=" ".join(reason.split()),
        )
    missing = [label for label, assertion in by_label.items() if assertion.id not in answers]
    if missing:
        raise GraderOutputInvalid("no verdict for %s" % ", ".join(missing))
    return [answers[assertion.id] for assertion in assertions]


class Grader:
    """Grades one turn with one call; a second call only if the first is unusable."""

    def __init__(
        self,
        client: llm.StructuredLLM,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        timeout: float = GRADER_TIMEOUT_SECONDS,
    ) -> None:
        """*model* defaults to ``llm.reflection_grader_model()`` (env override,
        then the D1 default); *reasoning_effort* to the lowest the model accepts."""
        self.client = client
        self.model = model or llm.reflection_grader_model()
        self.reasoning_effort = reasoning_effort or llm.lowest_reasoning_effort(self.model)
        self.timeout = timeout

    def _attempt(self, messages, schema, assertions, calls) -> List[Verdict]:
        entry: Dict[str, Any] = {"role": "grader", "model": self.model, "status": "error", "cost_usd": None}
        calls.append(entry)
        started = time.monotonic()
        try:
            with llm.call_role("grader"):
                result = self.client.complete_json(messages, schema, self.model, self.timeout, self.reasoning_effort)
        finally:
            entry["latency_ms"] = int((time.monotonic() - started) * 1000)
        cost = llm.estimate_cost_usd(result.model or self.model, result.usage)
        entry.update(result.usage.to_dict(), status="ok", model=result.model or self.model,
                     cost_usd=str(cost) if cost is not None else None)
        return parse_grader_output(result.data, assertions)

    def grade(self, conversation: Conversation, reply: str, assertions: Sequence[Assertion]) -> GradeResult:
        """Never raises for a provider or parsing failure: after two unusable
        attempts the result has ``verdicts=None`` and ``error`` set, and the
        runner reports the turn as ungraded."""
        messages = build_grader_messages(conversation, reply, assertions)
        schema = grader_schema([label for label, _ in labelled(assertions)])
        outcome = GradeResult(None, self.model, self.reasoning_effort)
        for _ in range(2):
            try:
                outcome.verdicts = self._attempt(messages, schema, assertions, outcome.calls)
                outcome.error = None
                return outcome
            except (GraderOutputInvalid, SpendLedgerRefusal) as exc:
                outcome.error = "%s: %s" % (type(exc).__name__, exc)
                if isinstance(exc, SpendLedgerRefusal):
                    break  # the cap is reached; a second attempt would be refused too
            except Exception as exc:  # noqa: BLE001 -- a provider failure; its text is not kept
                outcome.error = type(exc).__name__
        return outcome

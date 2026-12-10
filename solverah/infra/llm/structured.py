"""The structured-output seam for the Reflection Engine (spec section 5.3, 21.4).

One method, one shape: hand the provider a list of chat messages and a JSON
Schema, get back one JSON object plus what the call consumed. Everything
provider-specific -- the SDK, the structured-output flag, the key, how usage is
reported -- lives behind :class:`StructuredLLM`, so no provider name appears
outside ``infra/llm``.

The real adapter (wave 2, 2026-12-07) is
:class:`solverah.infra.llm.openai_structured.OpenAIStructuredLLM`.
:func:`get_structured_llm` returns it when the provider key is set and raises
:class:`LLMProviderUnavailable` otherwise -- the ONLY place that failure is
raised, so a turn never discovers a missing provider halfway through. The
routes map it to a typed 503, exactly as a missing key does for the CompanyLens
clients. Tests substitute :class:`FakeStructuredLLM` by patching
``solverah.infra.llm.get_structured_llm`` -- the client boundary, never deeper --
so nothing under ``tests/reflection/`` can reach a network or read a key.

When ``SOLVERAH_LLM_SPEND_LEDGER`` is set, every adapter call goes through the
D3 spend ledger (:mod:`.spend_ledger`): it is refused before it is sent if it
could take the recorded total past ``SOLVERAH_LLM_SPEND_CAP_USD``, and recorded
after. :func:`call_role` labels the ledger line with what the call was for.

The model ids are decided (D1, 2026-12-07): the main call runs on
:data:`DEFAULT_REFLECTION_MODEL` at reasoning effort ``low`` (the API rejects
``none`` for that model), the safety call on
:data:`DEFAULT_REFLECTION_SAFETY_MODEL` at ``none``. Each has an env override,
read per call, like ``SOLVERAH_AGENT_MODEL``. Any other model is a cost
decision for Sebastian first, and ``pricing.PRICES_USD_PER_MTOK`` needs its row
or the turn log's cost comes back ``None``.

The per-call ``timeout`` is the caller's budget for ONE attempt. A real adapter
must pass it to the SDK and must not retry inside it: the Reflection service
owns retries and the whole-turn budget, because a turn runs inside a gunicorn
request with a 30-second timeout.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import threading
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import (
    Any,
    Callable,
    Deque,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Union,
)

__all__ = [
    "DEFAULT_REFLECTION_GRADER_MODEL",
    "DEFAULT_REFLECTION_MODEL",
    "DEFAULT_REFLECTION_SAFETY_MODEL",
    "FakeStructuredLLM",
    "LOWEST_REASONING_EFFORT",
    "REFLECTION_GRADER_MODEL_VAR",
    "call_role",
    "current_call_role",
    "REFLECTION_MODEL_VAR",
    "REFLECTION_REASONING_EFFORT",
    "REFLECTION_SAFETY_MODEL_VAR",
    "REFLECTION_SAFETY_REASONING_EFFORT",
    "StructuredCall",
    "StructuredLLM",
    "StructuredResult",
    "Usage",
    "get_structured_llm",
    "lowest_reasoning_effort",
    "reflection_grader_model",
    "reflection_model",
    "reflection_safety_model",
    "structured_llm_from_key_file",
    "worst_case_call_usd",
]

#: Main call (D1, 2026-12-07). ``SOLVERAH_REFLECTION_MODEL`` overrides it.
DEFAULT_REFLECTION_MODEL = "gpt-6.2-sol"
REFLECTION_MODEL_VAR = "SOLVERAH_REFLECTION_MODEL"
#: The API rejects ``none`` for the main model, so ``low`` is the floor.
REFLECTION_REASONING_EFFORT = "low"

#: Safety call (D1, 2026-12-07). ``SOLVERAH_REFLECTION_SAFETY_MODEL`` overrides it.
DEFAULT_REFLECTION_SAFETY_MODEL = "gpt-6-luna"
REFLECTION_SAFETY_MODEL_VAR = "SOLVERAH_REFLECTION_SAFETY_MODEL"
REFLECTION_SAFETY_REASONING_EFFORT = "none"

#: Eval grader (D1/D3, 2026-12-07): the starting default, compared against the
#: main model at M4. ``SOLVERAH_REFLECTION_GRADER_MODEL`` overrides it. Only the
#: eval harness (``reflection_eval/``) calls it; no web request does.
DEFAULT_REFLECTION_GRADER_MODEL = "gpt-6.2-astra"
REFLECTION_GRADER_MODEL_VAR = "SOLVERAH_REFLECTION_GRADER_MODEL"

#: The lowest reasoning effort each priced model accepts, as measured against
#: the API (see ``lowest_reasoning_effort``). A model the API rejects ``none``
#: for is listed at ``low``.
LOWEST_REASONING_EFFORT: Dict[str, str] = {
    "gpt-6.2-sol": "low",  # ``none`` is a 400 (2026-12-07, again 2026-12-08)
    "gpt-6-luna": "none",  # accepts ``none`` and ``low`` (2026-12-08 probe)
    "gpt-6.2-astra": "low",  # ``none`` is a 400: "Supported values are: low,
    # medium, high, xhigh, max" (wave 3A probe, 2026-12-08)
}


@dataclass(frozen=True)
class Usage:
    """Tokens one call consumed, in one provider-neutral shape.

    Conventions (an adapter converts to these):

    * ``input_tokens`` is ALL input tokens, cached ones included;
      ``cached_input_tokens`` is the cached subset.
    * ``output_tokens`` is ALL output tokens, reasoning included;
      ``reasoning_tokens`` is the reasoning subset, or ``None`` when the
      provider does not report it. Reasoning is billed as output.
    * ``cache_write_tokens`` is the subset of ``input_tokens`` written to the
      provider's prompt cache by this call. It is disjoint from
      ``cached_input_tokens`` and is billed at the cache-write rate instead
      of the input rate (``pricing.CACHE_WRITE_MULTIPLIER``).
    """

    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: Optional[int] = None
    cache_write_tokens: int = 0

    def to_dict(self) -> Dict[str, Optional[int]]:
        return {
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
        }


@dataclass(frozen=True)
class StructuredResult:
    """One answered call: the parsed JSON object, its usage, and the model that served it."""

    data: Dict[str, Any]
    usage: Usage
    model: str


class StructuredLLM(Protocol):
    """A provider that answers one chat request with one JSON object."""

    def complete_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, Any],
        model: str,
        timeout: float,
        reasoning_effort: Optional[str] = None,
    ) -> StructuredResult:
        """Return the provider's JSON answer and its usage.

        Args:
            messages: ``[{"role": "system"|"user"|"assistant", "content": str}]``.
                Several ``system`` messages may appear (the escalation and
                re-run instructions are appended as ``system``); an adapter for
                a provider that takes one system prompt merges them. A
                message may also carry ``"cache_breakpoint": True``: the
                prompt up to and including it is a reusable prefix the
                provider should cache. An adapter whose provider has no such
                marker ignores it.
            schema: JSON Schema the answer must satisfy. The caller still parses
                and validates the result -- structured-output modes differ in
                how strictly they hold to a schema.
            model: The exact model id.
            timeout: Seconds for this one attempt.
            reasoning_effort: Passed through to the provider unchanged
                (``"none"``, ``"low"``, ...); ``None`` leaves the provider default.

        Raises:
            Exception: anything the call fails with (timeout, HTTP error,
                unparseable body, a refusal by the spend ledger). The caller
                treats it as a failed attempt. ``LLMProviderUnavailable`` is
                NOT raised here: :func:`get_structured_llm` raises it before a
                client exists, so a turn never meets it halfway through.
        """
        ...


@dataclass(frozen=True)
class StructuredCall:
    """One call :class:`FakeStructuredLLM` received, as the test reads it back."""

    messages: List[Dict[str, str]]
    schema: Mapping[str, Any]
    model: str
    timeout: float
    reasoning_effort: Optional[str]


ScriptItem = Union[Dict[str, Any], BaseException, Callable[[StructuredCall], Dict[str, Any]]]


@dataclass
class FakeStructuredLLM:
    """A scripted :class:`StructuredLLM` for deterministic tests.

    ``script`` is either a callable ``(StructuredCall) -> dict`` answering every
    call, or a sequence consumed one item per call, where each item is a dict to
    return, an exception to raise, or a callable answering that one call. Every
    call is recorded in :attr:`calls` before it is answered, so a test can assert
    on what was sent even when the answer is an exception.

    Every answer reports :attr:`usage` (configurable) and echoes the requested
    model id. Thread-safe: the Reflection service calls it from a thread pool.
    """

    script: Union[Sequence[ScriptItem], Callable[[StructuredCall], Dict[str, Any]]] = ()
    usage: Usage = field(default_factory=lambda: Usage(input_tokens=1000, output_tokens=200))
    calls: List[StructuredCall] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: Optional[Deque[ScriptItem]] = (
            None if callable(self.script) else deque(self.script)
        )

    def complete_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, Any],
        model: str,
        timeout: float,
        reasoning_effort: Optional[str] = None,
    ) -> StructuredResult:
        call = StructuredCall(
            messages=[dict(message) for message in messages],
            schema=schema,
            model=model,
            timeout=timeout,
            reasoning_effort=reasoning_effort,
        )
        with self._lock:
            self.calls.append(call)
            if self._queue is None:
                item: ScriptItem = self.script  # type: ignore[assignment]
            elif self._queue:
                item = self._queue.popleft()
            else:
                raise AssertionError(
                    "FakeStructuredLLM script exhausted after %d call(s)" % len(self.calls)
                )
        if isinstance(item, BaseException):
            raise item
        data = item(call) if callable(item) else dict(item)
        return StructuredResult(data=data, usage=self.usage, model=model)

    @property
    def remaining(self) -> int:
        """Scripted answers not yet consumed (0 for a callable script)."""
        with self._lock:
            return len(self._queue) if self._queue is not None else 0


_CALL_ROLE: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "solverah_llm_call_role", default=None
)


@contextlib.contextmanager
def call_role(role: Optional[str]) -> Iterator[None]:
    """Label the structured calls made inside the block (``main``, ``safety``...).

    Read by the spend ledger for its ``role`` column. A context variable, so a
    label set in one pool thread never leaks into another.
    """
    token = _CALL_ROLE.set(role)
    try:
        yield
    finally:
        _CALL_ROLE.reset(token)


def current_call_role() -> Optional[str]:
    """The label set by the innermost :func:`call_role`, or ``None``."""
    return _CALL_ROLE.get()


def get_structured_llm() -> StructuredLLM:
    """Return the configured structured-output client.

    The adapter is cheap to build: the SDK client behind it is one shared
    instance, created on the first call. The key is read here, per call to this
    function, like every other client in this package.

    Raises:
        LLMProviderUnavailable: the SDK is not installed, ``OPENAI_API_KEY`` is
            unset or blank, or the spend ledger is switched on but misconfigured.
            Raised before anything is written or sent; never raised from a call.
    """
    from . import LLMProviderUnavailable
    from . import openai_structured, spend_ledger

    if not openai_structured.sdk_available():
        raise LLMProviderUnavailable("the structured-output provider SDK is not installed")
    api_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        raise LLMProviderUnavailable("OPENAI_API_KEY is not set")
    try:
        ledger = spend_ledger.ledger_from_env()
    except spend_ledger.SpendLedgerMisconfigured as exc:
        raise LLMProviderUnavailable(str(exc)) from exc
    return openai_structured.OpenAIStructuredLLM(api_key=api_key, ledger=ledger)


def structured_llm_from_key_file(env_file: Any) -> StructuredLLM:
    """The structured-output client for a hand-run dev script, keyed from a file.

    Reads ONE value from *env_file* -- the provider key -- and nothing else,
    and loads nothing into the process environment: the repo's ``.env`` also
    holds the production ``DATABASE_URL``, which a dev script must never
    pick up. The key is never logged. The spend ledger comes from the
    environment exactly as in :func:`get_structured_llm`.

    Raises:
        LLMProviderUnavailable: no SDK, no key in the file, or a misconfigured ledger.
    """
    from dotenv import dotenv_values

    from . import LLMProviderUnavailable
    from . import openai_structured, spend_ledger

    if not openai_structured.sdk_available():
        raise LLMProviderUnavailable("the structured-output provider SDK is not installed")
    api_key = (dotenv_values(env_file).get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        raise LLMProviderUnavailable("the key file holds no provider key")
    try:
        ledger = spend_ledger.ledger_from_env()
    except spend_ledger.SpendLedgerMisconfigured as exc:
        raise LLMProviderUnavailable(str(exc)) from exc
    return openai_structured.OpenAIStructuredLLM(api_key=api_key, ledger=ledger)


def worst_case_call_usd(model: str, input_chars: int, messages: int = 1) -> Optional[Decimal]:
    """The most one structured call to *model* can cost, or
    ``None`` for an unpriced model: *input_chars* of prompt over *messages*
    messages, counted the way the spend ledger counts them, plus the adapter's
    whole output ceiling. A hand-run script uses it for its own budget stop."""
    from . import openai_structured, spend_ledger

    tokens = spend_ledger.estimate_input_tokens(["x" * max(0, input_chars)]) + 16 * max(0, messages - 1)
    return spend_ledger.worst_case_cost_usd(model, tokens, openai_structured.STRUCTURED_MAX_OUTPUT_TOKENS)


def reflection_grader_model() -> str:
    """The eval grader model. ``SOLVERAH_REFLECTION_GRADER_MODEL`` wins when set."""
    return os.environ.get(REFLECTION_GRADER_MODEL_VAR, "").strip() or DEFAULT_REFLECTION_GRADER_MODEL


def lowest_reasoning_effort(model: str) -> str:
    """The lowest reasoning effort *model* accepts (:data:`LOWEST_REASONING_EFFORT`).

    A dated snapshot id is read as its alias. A model missing from the table
    gets ``low``: every reasoning model accepts it, and ``none`` is a 400 on
    the ones that do not.
    """
    from .pricing import _SNAPSHOT_SUFFIX

    effort = LOWEST_REASONING_EFFORT.get(model)
    if effort is None:
        match = _SNAPSHOT_SUFFIX.match(model or "")
        if match:
            effort = LOWEST_REASONING_EFFORT.get(match.group("alias"))
    return effort or "low"


def reflection_model() -> str:
    """The Reflection main-call model. ``SOLVERAH_REFLECTION_MODEL`` wins when set."""
    return os.environ.get(REFLECTION_MODEL_VAR, "").strip() or DEFAULT_REFLECTION_MODEL


def reflection_safety_model() -> str:
    """The Reflection safety-call model. ``SOLVERAH_REFLECTION_SAFETY_MODEL`` wins when set."""
    return (
        os.environ.get(REFLECTION_SAFETY_MODEL_VAR, "").strip() or DEFAULT_REFLECTION_SAFETY_MODEL
    )

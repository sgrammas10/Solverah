"""The OpenAI adapter behind :class:`~solverah.infra.llm.structured.StructuredLLM`.

Decision D1 (Sebastian, 2026-12-07): the Reflection Engine runs on OpenAI.

WHICH API. The Responses API (``client.responses.create``), chosen over Chat
Completions because, in the pinned ``openai`` SDK, it is the surface that
carries all four things this seam needs in one request:

* strict JSON-schema output -- ``text={"format": {"type": "json_schema",
  "strict": True, ...}}``;
* reasoning effort -- ``reasoning={"effort": ...}`` (``none`` and ``low`` are
  both values the SDK types accept; the model decides which it honours);
* ``store=False`` -- a conversation about someone's job is not kept on the
  provider's side for later retrieval (the Responses API stores by default);
* usage with the cached-input and reasoning subsets reported separately.

PROMPT CACHING (fixed 2026-12-08). On the GPT-6.2 models a cache lookup only
happens at a BOUNDARY: an explicit breakpoint, the implicit one (the end of
the latest user message), earlier message endings, and the end of the initial
run of developer messages. A boundary inside that run is never looked up
unless it is marked. The Reflection prompt opens with several system messages
(system prompt, reference, entry, records, state), so before this fix the
only boundary in the shared part was after STATE, which differs per
conversation. Two conversations shared ~3,000 identical leading tokens and
still cached 0 of them; only a repeat of a whole prompt (a re-run) hit.

The fix: a message the caller marks ``"cache_breakpoint": True`` is sent as
an ``input_text`` content block carrying ``prompt_cache_breakpoint: {"mode":
"explicit"}``. The request stays in the default implicit mode, which writes
the implicit breakpoint plus up to the latest three explicit ones. A cache
write costs 1.25x the input rate (``pricing.CACHE_WRITE_MULTIPLIER``); a read
costs 0.05x on ``gpt-6.2-sol``. ``prompt_cache_key`` (one key per output
schema) no longer affects routing on these models -- routing is automatic --
and is kept as the accounting label.

IPv4 ONLY (2026-12-08). The shared client connects from ``0.0.0.0``, which
makes every socket AF_INET: ``socket.create_connection`` skips the IPv6
addresses at once instead of waiting for them. On the development machine
both IPv6 addresses of the API host time out on connect (~21 s each), so a
fresh process paid 20-45 s on its first call and blew the 8 s main-call
budget. The endpoint serves IPv4, so this is safe in production too. Because
an explicit transport is passed, proxy settings from the environment are not
read; nothing here uses a proxy.

FAILURES. Nothing here raises ``LLMProviderUnavailable`` --
:func:`~solverah.infra.llm.structured.get_structured_llm` checks the SDK and
the key before an adapter exists. Every failure of a call is an ordinary
exception (SDK error, :class:`StructuredOutputError`, a ledger refusal) that
the Reflection turn loop counts as a failed attempt.

RETRIES AND TIME. One shared SDK client per process, built lazily behind a
lock, with ``max_retries=0`` and the IPv4 transport above: the Reflection
service owns retries and the whole-turn budget. The caller's per-call
``timeout`` goes to the SDK on every request.

OUTPUT CEILING. :data:`STRUCTURED_MAX_OUTPUT_TOKENS` caps every call's output
(reasoning included). It bounds one call's cost, which is what lets the spend
ledger compute a worst case before sending.
"""

from __future__ import annotations

import hashlib
import json
import threading
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .pricing import estimate_cost_usd
from .spend_ledger import SpendLedger, SpendLedgerRefusal, estimate_input_tokens, worst_case_cost_usd
from .structured import StructuredResult, Usage, current_call_role

try:
    import httpx2
    from openai import DefaultHttpxClient, OpenAI
except Exception:  # pragma: no cover - the SDK is pinned in requirements.txt
    OpenAI = None  # type: ignore[assignment,misc]
    DefaultHttpxClient = None  # type: ignore[assignment,misc]
    httpx2 = None  # type: ignore[assignment]

#: Bind every outgoing socket to the IPv4 wildcard address: IPv4 only.
IPV4_LOCAL_ADDRESS = "0.0.0.0"

__all__ = [
    "OpenAIStructuredLLM",
    "STRUCTURED_MAX_OUTPUT_TOKENS",
    "StructuredOutputError",
    "build_request",
    "parse_response",
    "sdk_available",
    "strict_schema_problems",
    "usage_from_response",
]

#: ASSUMPTION (wave 2): output ceiling per call, reasoning tokens included. The
#: main answer is a few hundred tokens of JSON; at reasoning effort ``low`` the
#: reasoning adds a few hundred more. 4,096 leaves room for a long reply and
#: bounds a worst-case main call at about $0.04 of output.
STRUCTURED_MAX_OUTPUT_TOKENS = 4096

_ROLES = frozenset({"system", "developer", "user", "assistant"})

_client_lock = threading.Lock()
_shared: Optional[Tuple[str, Any]] = None


class StructuredOutputError(RuntimeError):
    """The provider answered, but not with one complete JSON object."""


def sdk_available() -> bool:
    """Whether the SDK imported."""
    return OpenAI is not None


def ipv4_http_client():
    """The SDK's default HTTP client (its timeout and redirect defaults) on a
    transport that connects over IPv4 only. See the module docstring.

    Passing a transport replaces the SDK's pool limits (1000 connections / 100
    keep-alive) with the transport's own defaults (100 / 20). The Reflection
    pool runs at most 32 calls at once, so 100 is ample."""
    return DefaultHttpxClient(transport=httpx2.HTTPTransport(local_address=IPV4_LOCAL_ADDRESS))


def _shared_client(api_key: str):
    """The process's one SDK client for this key, built on first use."""
    global _shared
    with _client_lock:
        if _shared is None or _shared[0] != api_key:
            if OpenAI is None:  # pragma: no cover - get_structured_llm checks first
                raise RuntimeError("the provider SDK is not installed")
            _shared = (api_key, OpenAI(api_key=api_key, max_retries=0, http_client=ipv4_http_client()))
        return _shared[1]


def _schema_name(schema: Mapping[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps(schema, sort_keys=True).encode("utf-8")).hexdigest()
    return "structured_%s" % digest[:16]


def build_request(
    messages: Sequence[Mapping[str, str]],
    schema: Mapping[str, Any],
    model: str,
    reasoning_effort: Optional[str],
    max_output_tokens: int = STRUCTURED_MAX_OUTPUT_TOKENS,
) -> Dict[str, Any]:
    """The keyword arguments for ``responses.create``, minus the timeout.

    A message marked ``"cache_breakpoint": True`` becomes one ``input_text``
    block with an explicit cache breakpoint; every other message keeps plain
    string content. An assistant message cannot carry one.
    """
    input_items: List[Dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role not in _ROLES:
            raise ValueError("unsupported message role %r" % (role,))
        text = str(message.get("content") or "")
        if message.get("cache_breakpoint"):
            if role == "assistant":
                raise ValueError("an assistant message cannot carry a cache breakpoint")
            content: Any = [{"type": "input_text", "text": text, "prompt_cache_breakpoint": {"mode": "explicit"}}]
        else:
            content = text
        input_items.append({"role": role, "content": content})
    name = _schema_name(schema)
    request: Dict[str, Any] = {
        "model": model,
        "input": input_items,
        "text": {"format": {"type": "json_schema", "name": name, "schema": dict(schema), "strict": True}},
        "max_output_tokens": max_output_tokens,
        "store": False,
        "prompt_cache_key": name,
    }
    if reasoning_effort is not None:
        request["reasoning"] = {"effort": reasoning_effort}
    return request


def _int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def usage_from_response(response: Any) -> Optional[Usage]:
    """Map the provider's usage onto :class:`Usage`; ``None`` if none was reported.

    Both providers' conventions match :class:`Usage`: ``input_tokens`` includes
    the cached subset and ``output_tokens`` the reasoning subset.
    """
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    input_details = getattr(usage, "input_tokens_details", None)
    output_details = getattr(usage, "output_tokens_details", None)
    reasoning = getattr(output_details, "reasoning_tokens", None) if output_details is not None else None
    return Usage(
        input_tokens=_int(getattr(usage, "input_tokens", 0)),
        cached_input_tokens=_int(getattr(input_details, "cached_tokens", 0)) if input_details is not None else 0,
        cache_write_tokens=(
            _int(getattr(input_details, "cache_write_tokens", 0)) if input_details is not None else 0
        ),
        output_tokens=_int(getattr(usage, "output_tokens", 0)),
        reasoning_tokens=_int(reasoning) if reasoning is not None else None,
    )


def parse_response(response: Any) -> Dict[str, Any]:
    """The one JSON object in *response*.

    Raises:
        StructuredOutputError: the response is incomplete (for instance the
            output ceiling was hit), a refusal, empty, or not a JSON object.
    """
    status = getattr(response, "status", None)
    if status not in (None, "completed"):
        details = getattr(response, "incomplete_details", None)
        reason = getattr(details, "reason", None) if details is not None else None
        raise StructuredOutputError("response %s%s" % (status, " (%s)" % reason if reason else ""))
    for item in getattr(response, "output", None) or []:
        if getattr(item, "type", None) != "message":
            continue
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", None) == "refusal":
                raise StructuredOutputError("the model refused")
    text = getattr(response, "output_text", None)
    if not isinstance(text, str) or not text.strip():
        raise StructuredOutputError("the response has no output text")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise StructuredOutputError("the output text is not JSON") from exc
    if not isinstance(data, dict):
        raise StructuredOutputError("the output is not a JSON object")
    return data


def _billed_on_error(exc: BaseException) -> bool:
    """Whether a failed call may still have been billed.

    A 4xx answer is a rejection before any generation (bad model id, bad
    schema, auth): not billed. Anything else -- a timeout, a dropped
    connection, a 5xx -- may have generated output, so the ledger keeps the
    worst case. Conservative by design.
    """
    status = getattr(exc, "status_code", None)
    return not (isinstance(status, int) and 400 <= status < 500)


class OpenAIStructuredLLM:
    """:class:`StructuredLLM` on the OpenAI Responses API with strict JSON schema."""

    def __init__(
        self,
        *,
        api_key: str,
        ledger: Optional[SpendLedger] = None,
        client: Any = None,
        max_output_tokens: int = STRUCTURED_MAX_OUTPUT_TOKENS,
    ) -> None:
        """
        Args:
            api_key: Passed explicitly; this class never reads the environment.
            ledger: The D3 spend ledger, or ``None`` (production).
            client: An SDK client to use instead of the shared one (tests).
            max_output_tokens: The per-call output ceiling.
        """
        self._api_key = api_key
        self._ledger = ledger
        self._client = client
        self._max_output_tokens = max_output_tokens

    def _sdk(self):
        return self._client if self._client is not None else _shared_client(self._api_key)

    def complete_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, Any],
        model: str,
        timeout: float,
        reasoning_effort: Optional[str] = None,
    ) -> StructuredResult:
        request = build_request(messages, schema, model, reasoning_effort, self._max_output_tokens)

        reservation = None
        estimate = Decimal("0")
        if self._ledger is not None:
            input_tokens = estimate_input_tokens(
                [str(message.get("content") or "") for message in messages] + [json.dumps(request["text"])]
            )
            worst = worst_case_cost_usd(model, input_tokens, self._max_output_tokens)
            if worst is None:
                raise SpendLedgerRefusal(
                    "model %r has no price row, so the spend ledger cannot bound it" % model
                )
            estimate = worst
            reservation = self._ledger.reserve(model=model, estimate_usd=estimate, role=current_call_role())

        try:
            response = self._sdk().responses.create(**request, timeout=timeout)
        except Exception as exc:
            if reservation is not None:
                billed = _billed_on_error(exc)
                self._ledger.settle(
                    reservation,
                    cost_usd=estimate if billed else Decimal("0"),
                    status="error",
                    error=type(exc).__name__,
                    cost_basis="worst_case_on_error" if billed else "rejected_not_billed",
                )
            raise

        usage = usage_from_response(response)
        served = getattr(response, "model", None) or model
        if reservation is not None:
            cost = None
            if usage is not None:
                cost = estimate_cost_usd(served, usage)
                if cost is None:
                    cost = estimate_cost_usd(model, usage)
            self._ledger.settle(
                reservation,
                cost_usd=cost if cost is not None else estimate,
                usage=usage,
                served_model=served,
                cost_basis="usage" if cost is not None else "worst_case_no_usage",
            )

        data = parse_response(response)
        return StructuredResult(data=data, usage=usage or Usage(), model=served)


# ── strict-mode conformance ──────────────────────────────────────────────────

#: Keywords strict structured output accepts (the subset this repo uses plus
#: the documented string/number/array constraints).
_STRICT_KEYWORDS = frozenset(
    {
        "type", "properties", "required", "additionalProperties", "items", "enum",
        "anyOf", "description", "title", "const", "minItems", "maxItems", "minimum",
        "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "pattern",
        "format", "$defs", "$ref",
    }
)


def strict_schema_problems(schema: Mapping[str, Any]) -> List[str]:
    """Why *schema* would be refused in strict mode; empty when it conforms.

    Rules checked: the root is an object (not ``anyOf``); every object lists
    every property in ``required`` and sets ``additionalProperties: false``;
    only supported keywords appear. (An untyped ``enum`` is accepted: the
    2026-12-07 smoke check sent the safety schema, whose enums carry no
    ``type``, and strict mode took it.)
    """
    problems: List[str] = []

    def walk(node: Any, where: str) -> None:
        if not isinstance(node, Mapping):
            problems.append("%s: not a schema object" % where)
            return
        for key in node:
            if key not in _STRICT_KEYWORDS:
                problems.append("%s: unsupported keyword %r" % (where, key))
        is_object = node.get("type") == "object" or "properties" in node
        if is_object:
            properties = node.get("properties") or {}
            if node.get("additionalProperties") is not False:
                problems.append("%s: additionalProperties must be false" % where)
            if sorted(node.get("required") or []) != sorted(properties):
                problems.append("%s: every property must be required" % where)
            for name, child in properties.items():
                walk(child, "%s.%s" % (where, name))
        if "items" in node:
            walk(node["items"], "%s[]" % where)
        for index, branch in enumerate(node.get("anyOf") or []):
            walk(branch, "%s|anyOf[%d]" % (where, index))
        for name, child in (node.get("$defs") or {}).items():
            walk(child, "%s.$defs.%s" % (where, name))

    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        problems.append("root: must be an object schema")
    if isinstance(schema, Mapping) and "anyOf" in schema:
        problems.append("root: must not be anyOf")
    walk(schema, "root")
    return problems

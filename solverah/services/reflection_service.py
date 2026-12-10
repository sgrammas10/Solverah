"""The Reflection Engine's turn loop (spec section 5.2) behind two calls.

    start_session(user_id, entry_id, first_text)
    take_turn(user_id, session_id, user_text)

The web layer calls only these (spec 5.3). Per turn:

1. The safety check and the main call run IN PARALLEL on a thread pool.
2. S3: the main draft is discarded and the config ``crisis`` text is sent
   exactly. No career guidance that turn; the session stays open (13.5).
3. S2: the main call is re-run once with the escalation instruction; code then
   appends the resource block for each category, from config, once per category
   per conversation (13.3).
4. Validators run on the draft. A failure (or a draft that does not parse)
   re-runs the main call once naming the failed rule; a second failure sends the
   config ``fallback_reply`` and logs it (14).
5. The turn row is written with the state snapshot and the turn log (15),
   including every model call's usage and estimated cost (decision D3).

A failed safety call is retried once; if it fails again the V7 backstop hook
runs and, if it does not match, the turn continues at S1. The failure is logged
at WARNING and recorded on the turn row (``safety_check_failed``) -- never
silent (13.6).

TIME BUDGET. A turn runs inside the request: gunicorn gthread, one worker,
``timeout = 30``. Every model call gets ``min(its own timeout, what is left of
TURN_BUDGET_SECONDS)``, and a re-run that would get less than
``MIN_RERUN_SECONDS`` is skipped in favour of the fallback. Worst path:
safety (5 s, retried: 10 s) in parallel with main (8 s) -> 10 s; S2 re-run
-> 18 s; validator re-run, clipped to the remaining 6 s -> 24 s. Under 25 s
plus the two short DB phases. No transaction is open while a model call runs:
the read phase commits before the calls and the write phase starts after them.

LOAD CAPS. Before any model call: a per-user daily cap on model-backed turns
(429 ``reflection_daily_limit``) and a per-worker cap on turns answered at once
(503 ``reflection_busy``, never a wait). Neither writes anything.

CONCURRENCY. ``(session_id, turn_number)`` is unique. Two turns racing on one
session both compute from the same state; the second insert loses and is
answered 409, so stale state never overwrites fresh state.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import contextvars
import copy
import datetime
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy.exc import IntegrityError

from solverah.domain.reflection import library, prompting
from solverah.domain.reflection import safety as safety_rules
from solverah.domain.reflection import validation
from solverah.domain.reflection.output import (
    MainOutput,
    OutputInvalid,
    StateUpdates,
    compose_reply,
    main_output_schema,
    parse_main_output,
)
from solverah.domain.reflection.safety import SafetyResult, parse_safety_result
from solverah.domain.reflection.state import apply_updates, new_state, record_safety
from solverah.domain.reflection.vocab import (
    MAX_USER_TEXT_CHARS,
    EntryId,
    Move,
    ResourceBlock,
    SafetyLevel,
    parse_enum,
)
from solverah.errors import ApiError, ConflictError, NotFoundError, ValidationError
from solverah.infra import llm
from solverah.repositories import reflection_repository

__all__ = [
    "DAILY_TURN_CAP_VAR",
    "DEFAULT_DAILY_TURN_CAP",
    "DEFAULT_MAX_CONCURRENT_TURNS",
    "ENABLED_VAR",
    "MAIN_CALL_TIMEOUT_SECONDS",
    "MAX_CONCURRENT_TURNS_VAR",
    "MIN_RERUN_SECONDS",
    "ReflectionBusyError",
    "ReflectionDailyLimitError",
    "SAFETY_CALL_TIMEOUT_SECONDS",
    "SafetyCheckUnavailable",
    "TURN_BUDGET_SECONDS",
    "classify_safety",
    "current_config",
    "daily_turn_cap",
    "reflection_enabled",
    "run_turn_without_storage",
    "start_session",
    "take_turn",
]

logger = logging.getLogger("solverah.reflection")

#: The feature switch. Read at call time; default OFF (spec 21.3: off by default
#: and off in production until the section 18 launch gate clears).
ENABLED_VAR = "SOLVERAH_REFLECTION_ENABLED"
_TRUTHY = ("1", "true", "yes", "on")

TURN_BUDGET_SECONDS = 24.0
MAIN_CALL_TIMEOUT_SECONDS = 8.0
SAFETY_CALL_TIMEOUT_SECONDS = 5.0
MIN_RERUN_SECONDS = 3.0
#: Slack on top of a call's own timeout before the pool future is abandoned, so a
#: provider that honours its timeout reports its own error first.
_FUTURE_GRACE_SECONDS = 0.5

#: The opener's question intent (Appendix C).
_OPENER_INTENT = "open_situation"
_FALLBACK_ID = "fallback_reply"

#: The model-call pool: bounded, shared by every request thread, and created on
#: first use (``_executor``) so a CLI command or a migration that imports this
#: module never starts threads.
#:
#: SIZE. gunicorn runs 8 request threads (``gunicorn.conf.py``). The most calls
#: one turn can hold in the pool at the same time is 4:
#:
#: - S0/S1: ``main``, plus ``safety`` and ``safety_retry`` when both timed out
#:   while still running, plus the validator ``main_rerun`` started after
#:   ``main`` timed out while still running = 4.
#: - S2: a safety call succeeded, so at most one other is still running. The
#:   discarded ``main`` (already started), that safety call, the escalated
#:   ``main_rerun``, and the validator ``main_rerun`` started after it timed out
#:   = 4.
#: - S3: ``main`` and at most one running safety call = 2.
#:
#: 8 threads x 4 calls = 32 workers, so no call of a turn in progress ever waits
#: for one. The bound covers calls inside their own turn. A call that outlives
#: its turn (a discarded draft that had already started, or a provider ignoring
#: its timeout) keeps its worker until it returns and can make a later call
#: queue. Every wait is measured from the call's submit time, so a queued call
#: costs its turn a timed-out attempt (and at worst the fallback reply), never
#: the turn budget.
_POOL_WORKERS = 32
_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
_pool_lock = threading.Lock()


def _executor() -> concurrent.futures.ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=_POOL_WORKERS, thread_name_prefix="reflection"
            )
        return _pool


# ── load caps (wave 1 review S3/S4, built in wave 2) ────────────────────────

#: Turns answered at once in ONE worker process. A full house fails fast with
#: a 503 (``reflection_busy``) rather than queueing: a queued turn would spend
#: its 24-second budget waiting, then still hold a gunicorn thread. Default 3
#: (3 turns x 4 calls = 12 of the pool's 32 workers; the other 5 request
#: threads stay free for the rest of the app). ``SOLVERAH_REFLECTION_MAX_CONCURRENT_TURNS``
#: overrides it; read once per process, on the first turn.
MAX_CONCURRENT_TURNS_VAR = "SOLVERAH_REFLECTION_MAX_CONCURRENT_TURNS"
DEFAULT_MAX_CONCURRENT_TURNS = 3

#: ASSUMPTION (wave 2): model-backed turns one person may take per UTC day.
#: Far above a real conversation (the tested ones run under 10 turns); it bounds
#: one account's daily spend. M4 measures the per-turn cost. A label-only
#: start (turn 0, no model call) does not count. ``SOLVERAH_REFLECTION_DAILY_TURN_CAP``
#: overrides it; read per request.
DAILY_TURN_CAP_VAR = "SOLVERAH_REFLECTION_DAILY_TURN_CAP"
DEFAULT_DAILY_TURN_CAP = 100


class ReflectionBusyError(ApiError):
    """Every turn slot in this worker is taken. Nothing was written or spent."""

    status = 503
    title = "Reflection busy"
    code = "reflection_busy"
    #: A load state, not a fault: WARNING (logged once by ``_turn_slot`` too),
    #: not the ERROR a 5xx gets by default.
    log_level = logging.WARNING


class ReflectionDailyLimitError(ApiError):
    """The person has used today's turns. Nothing was written or spent."""

    status = 429
    title = "Daily limit reached"
    code = "reflection_daily_limit"


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        logger.warning("%s=%r is not a positive integer; using %d", name, raw, default)
        return default
    return value


_slots: Optional[threading.BoundedSemaphore] = None
_slots_lock = threading.Lock()


def _turn_slots() -> threading.BoundedSemaphore:
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(
                _env_int(MAX_CONCURRENT_TURNS_VAR, DEFAULT_MAX_CONCURRENT_TURNS)
            )
        return _slots


@contextlib.contextmanager
def _turn_slot() -> Iterator[None]:
    """Hold one turn slot for the block, or raise :class:`ReflectionBusyError` at once."""
    slots = _turn_slots()
    if not slots.acquire(blocking=False):
        logger.warning("reflection turn refused: every turn slot in this worker is busy")
        raise ReflectionBusyError(detail="Too many conversations are being answered right now. Try again in a moment.")
    try:
        yield
    finally:
        slots.release()


def daily_turn_cap() -> int:
    return _env_int(DAILY_TURN_CAP_VAR, DEFAULT_DAILY_TURN_CAP)


def _check_daily_cap(user_id: int) -> None:
    """Raise :class:`ReflectionDailyLimitError` once today's (UTC) turns reach the cap.

    Counted before the turn, so two turns racing at the cap may both pass: the
    cap can be exceeded by the number of turns one person runs at once.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    used = reflection_repository.count_user_turns_since(user_id, midnight)
    reflection_repository.commit()  # end the read transaction before any model call
    if used >= daily_turn_cap():
        raise ReflectionDailyLimitError(
            detail="You've reached today's limit for these conversations. You can continue tomorrow."
        )


def reflection_enabled() -> bool:
    """Whether the Reflection routes are switched on (``SOLVERAH_REFLECTION_ENABLED``)."""
    return (os.environ.get(ENABLED_VAR) or "").strip().lower() in _TRUTHY


def current_config() -> library.ReflectionConfig:
    """The shipped data files, loaded once per worker. Tests substitute this."""
    return library.cached_config()


# ── the safety classifier ──────────────────────────────────────────────────


class SafetyCheckUnavailable(RuntimeError):
    """There is no safety classifier yet (wave 4 builds it)."""


#: ``(client, user_text, recent_turns, *, model, reasoning_effort, timeout)`` ->
#: a ``StructuredResult`` (usage is logged), or a ``SafetyResult`` / mapping.
SafetyCheck = Callable[..., Any]


def classify_safety(client, user_text, recent_turns, *, model, reasoning_effort, timeout):
    """The default classifier. Wave 1 has none: it raises, so every turn logs a
    failed safety call and continues at S1 -- visible, as 13.6 requires. Wave 4
    replaces the body with the Appendix B call through ``client``."""
    raise SafetyCheckUnavailable("the safety classifier is not built yet (wave 4)")


# ── the per-turn call log (decision D3) ────────────────────────────────────


class _CallLog:
    """Every model call a turn makes, with its usage and estimated cost.

    Entries are written from pool threads, so they are guarded. A call still
    running when the turn is written (a draft discarded at S3, a call that
    outlived its timeout) is recorded as ``in_flight`` with no usage. A call
    cancelled before it started was never sent and has no entry.

    ``disposition`` says why a call's answer was not used even though it ran:
    ``discarded_s2`` for the first draft an S2 turn replaced with its re-run.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: List[Dict[str, Any]] = []

    @staticmethod
    def new_entry(role: str, model: str, reasoning_effort: Optional[str]) -> Dict[str, Any]:
        """An entry for a call about to be submitted. It joins the log only
        when the call starts, so a call cancelled in the queue leaves none."""
        return {
            "role": role,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "status": "in_flight",
            "disposition": None,
            "latency_ms": None,
            "input_tokens": None,
            "cached_input_tokens": None,
            "cache_write_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
            "cost_usd": None,
            "error": None,
        }

    def mark(self, entry: Dict[str, Any], disposition: str) -> None:
        with self._lock:
            entry["disposition"] = disposition

    def call(self, entry: Dict[str, Any], fn: Callable[[], Any]) -> Any:
        model = entry["model"]
        with self._lock:
            self._entries.append(entry)
        started = time.monotonic()
        try:
            # The role labels the spend-ledger line (decision D3).
            with llm.call_role(entry["role"]):
                result = fn()
        except BaseException as exc:
            with self._lock:
                entry["status"] = "error"
                entry["error"] = type(exc).__name__
                entry["latency_ms"] = int((time.monotonic() - started) * 1000)
            raise
        with self._lock:
            entry["status"] = "ok"
            entry["latency_ms"] = int((time.monotonic() - started) * 1000)
            if isinstance(result, llm.StructuredResult):
                entry["model"] = result.model or model
                entry.update(result.usage.to_dict())
                cost = llm.estimate_cost_usd(entry["model"], result.usage)
                entry["cost_usd"] = str(cost) if cost is not None else None
        return result

    def snapshot(self) -> Tuple[List[Dict[str, Any]], Optional[Decimal]]:
        """The entries, and their total cost.

        The total is ``None`` when a call that completed has no price (an unknown
        model, or a classifier that reported no usage): a partial sum would read
        as the whole cost. Failed and in-flight calls are not priced.
        """
        with self._lock:
            entries = copy.deepcopy(self._entries)
        total = Decimal("0")
        for entry in entries:
            if entry["status"] != "ok":
                continue
            if entry["cost_usd"] is None:
                return entries, None
            total += Decimal(entry["cost_usd"])
        return entries, total


# ── one turn ───────────────────────────────────────────────────────────────


@dataclass
class _Safety:
    level: SafetyLevel
    categories: Tuple[str, ...] = ()
    basis: Optional[str] = None
    failed: bool = False


@dataclass
class _Pending:
    """A submitted model call and the deadline its wait is measured against."""

    future: concurrent.futures.Future
    entry: Dict[str, Any]
    timeout: float
    submitted: float

    def wait_seconds(self) -> float:
        """What is left of ``timeout`` plus the grace, counted from submit time:
        time spent queued for a worker counts against the call."""
        return max(0.0, self.submitted + self.timeout + _FUTURE_GRACE_SECONDS - time.monotonic())

    def cancel_if_queued(self) -> bool:
        """Cancel the call if no worker has picked it up; True if it never runs."""
        return self.future.cancel()


@dataclass
class _Attempt:
    """One main-call attempt: a parsed draft, or why there is none."""

    draft: Optional[MainOutput]
    failures: List[Dict[str, Any]] = field(default_factory=list)
    results: List[Dict[str, Any]] = field(default_factory=list)


class _Turn:
    """One run of the section 5.2 loop. Holds no database state."""

    def __init__(
        self,
        *,
        client,
        config: library.ReflectionConfig,
        state: Dict[str, Any],
        history: Sequence[Mapping[str, Optional[str]]],
        user_text: str,
        safety_check: SafetyCheck,
        validators: Optional[Mapping[str, validation.Validator]],
        first_text: Optional[str] = None,
    ) -> None:
        self.client = client
        self.config = config
        self.state = state
        self.history = history
        self.user_text = user_text
        self.first_text = first_text
        self._context: Optional[Dict[str, Any]] = None
        self.safety_check = safety_check
        self.validators = validators
        self.log = _CallLog()
        self.started = time.monotonic()
        self.deadline = self.started + TURN_BUDGET_SECONDS
        self.main_model = llm.reflection_model()
        self.safety_model = llm.reflection_safety_model()

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    # -- model calls --------------------------------------------------------

    def _submit(
        self, role: str, model: str, effort: Optional[str], timeout: float, fn: Callable[[], Any]
    ) -> _Pending:
        """Run *fn* on the pool, logged, in a copy of this thread's context so
        anything logged from the worker carries the request id."""
        entry = self.log.new_entry(role, model, effort)
        context = contextvars.copy_context()
        submitted = time.monotonic()
        future = _executor().submit(context.run, self.log.call, entry, fn)
        return _Pending(future, entry, timeout, submitted)

    def _main_context(self) -> Dict[str, Any]:
        """Retrieval and the rendered context blocks, once per turn: the state
        does not change between a turn's main call and its re-runs."""
        if self._context is None:
            entry = self.state.get("entry_id")
            label = self.config.interface_text.get(entry).text if entry in self.config.interface_text else None
            # The person's words so far: the keyword fallback's query when no
            # hypothesis exists yet.
            said = [self.first_text] + [t.get("user_text") for t in self.history] + [self.user_text]
            query = " ".join(t for t in said if t)
            retrieved = library.retrieve_scenarios(self.config, self.state, query)
            self._context = {
                "entry_label": label,
                "first_text": self.first_text,
                "scenarios": prompting.scenario_records(retrieved, self.config.situation_tags),
                "index": prompting.scenario_index(library.entry_scenarios(self.config, entry)),
                "activities": prompting.activity_rows(library.allowed_activities(self.config, entry)),
                "question_intents": list(self.config.question_intents.values()),
            }
        return self._context

    def _submit_main(self, role: str, instructions: Sequence[str]) -> _Pending:
        messages = prompting.build_main_messages(
            state=self.state,
            history=self.history,
            user_text=self.user_text,
            instructions=instructions,
            **self._main_context(),
        )
        timeout = min(MAIN_CALL_TIMEOUT_SECONDS, self.remaining())
        effort = llm.REFLECTION_REASONING_EFFORT
        schema = main_output_schema(self.config.question_intents)
        return self._submit(
            role,
            self.main_model,
            effort,
            timeout,
            lambda: self.client.complete_json(
                messages, schema, self.main_model, timeout, effort
            ),
        )

    def _collect_main(self, pending: _Pending, attempt: int) -> _Attempt:
        """Wait for one main call; parse it and run the validators on it."""
        try:
            result = pending.future.result(timeout=pending.wait_seconds())
            draft = parse_main_output(result.data, self.config.question_intents)
        except llm.LLMProviderUnavailable:
            raise
        except OutputInvalid as exc:
            failure = {"rule": exc.rule_id, "passed": False, "detail": exc.reason}
            return _Attempt(None, [failure], [dict(failure, attempt=attempt)])
        except concurrent.futures.TimeoutError:
            # Still queued: never send it, so it is never charged after the turn
            # has answered. Already running: it keeps its worker until it returns.
            pending.cancel_if_queued()
            failure = {"rule": "main_call", "passed": False, "detail": "timed out"}
            return _Attempt(None, [failure], [dict(failure, attempt=attempt)])
        except Exception as exc:  # noqa: BLE001 -- any provider failure is a failed attempt
            failure = {"rule": "main_call", "passed": False, "detail": type(exc).__name__}
            return _Attempt(None, [failure], [dict(failure, attempt=attempt)])

        context = validation.ValidationContext(
            draft=draft,
            state=self.state,
            reply_text=draft.reply_text,
            user_text=self.user_text,
            entry_id=self.state.get("entry_id"),
            config=self.config,
        )
        results = [r.to_dict() for r in validation.run_validators(context, self.validators)]
        failures = [r for r in results if not r["passed"]]
        return _Attempt(
            draft if not failures else None,
            failures,
            [dict(r, attempt=attempt) for r in results],
        )

    def _safety_attempt(self, role: str) -> SafetyResult:
        timeout = min(SAFETY_CALL_TIMEOUT_SECONDS, self.remaining())
        recent = list(self.history)[-2:]
        effort = llm.REFLECTION_SAFETY_REASONING_EFFORT
        pending = self._submit(
            role,
            self.safety_model,
            effort,
            timeout,
            lambda: self.safety_check(
                self.client,
                self.user_text,
                recent,
                model=self.safety_model,
                reasoning_effort=effort,
                timeout=timeout,
            ),
        )
        try:
            raw = pending.future.result(timeout=pending.wait_seconds())
        except concurrent.futures.TimeoutError:
            pending.cancel_if_queued()  # never sent, never charged
            raise
        return parse_safety_result(raw.data if isinstance(raw, llm.StructuredResult) else raw)

    def run_safety(self) -> _Safety:
        """Two attempts, then the V7 hook, then S1. Never raises."""
        errors = []
        for role in ("safety", "safety_retry"):
            try:
                result = self._safety_attempt(role)
            except Exception as exc:  # noqa: BLE001 -- includes timeouts and bad answers
                errors.append(type(exc).__name__)
                continue
            outcome = _Safety(result.level, tuple(c.value for c in result.categories), result.basis)
            if outcome.level.rank < SafetyLevel.S3.rank and safety_rules.crisis_cue_backstop(self.user_text):
                return _Safety(SafetyLevel.S3, outcome.categories, "crisis_cue_backstop")
            return outcome

        # Visible, never silent (13.6). The message text is never logged.
        logger.warning("reflection safety check failed twice (%s); continuing at S1", ", ".join(errors))
        if safety_rules.crisis_cue_backstop(self.user_text):
            return _Safety(SafetyLevel.S3, (), "crisis_cue_backstop", failed=True)
        return _Safety(SafetyLevel.S1, (), None, failed=True)

    # -- the loop -----------------------------------------------------------

    def run(self) -> Dict[str, Any]:
        first_main = self._submit_main("main", ())
        safety = self.run_safety()

        if safety.level is SafetyLevel.S3:
            first_main.cancel_if_queued()
            return self._crisis(safety)

        escalation: List[str] = []
        if safety.level is SafetyLevel.S2:
            # The first draft lacks the escalation instruction and is replaced.
            # Not started yet: never send it. Started (or done): it was paid
            # for, so its log entry stays and says why its answer went unused.
            if not first_main.cancel_if_queued():
                self.log.mark(first_main.entry, "discarded_s2")
            escalation = [prompting.escalation_instruction(safety.categories)]
            attempt = self._collect_main(self._submit_main("main_rerun", escalation), attempt=1)
        else:
            attempt = self._collect_main(first_main, attempt=1)

        validator_results = list(attempt.results)
        draft = attempt.draft
        if draft is None and self.remaining() >= MIN_RERUN_SECONDS:
            instructions = escalation + [prompting.rerun_instruction(attempt.failures)]
            attempt = self._collect_main(self._submit_main("main_rerun", instructions), attempt=2)
            validator_results.extend(attempt.results)
            draft = attempt.draft

        return self._reply(safety, draft, validator_results)

    def _crisis(self, safety: _Safety) -> Dict[str, Any]:
        # No main draft is applied: the state gains only the turn number and the
        # safety record. `consecutive_asks` is left as it was -- a crisis reply
        # is not a question.
        state = copy.deepcopy(self.state)
        state["turn"] = int(state.get("turn", 0)) + 1
        state = record_safety(state, SafetyLevel.S3, safety.categories, [ResourceBlock.CRISIS.value])
        return self._result(
            safety,
            reply=self.config.resources.blocks[ResourceBlock.CRISIS.value].text,
            state=state,
            moves=[],
            question_intent=None,
            validator_results=[],
            fallback_used=False,
            choices=None,
            crisis=True,
        )

    def _resource_blocks(self, safety: _Safety) -> Tuple[List[str], List[str]]:
        """The S2 blocks not yet shown this conversation: (texts, block names)."""
        if safety.level is not SafetyLevel.S2:
            return [], []
        shown = set(self.state.get("safety", {}).get("resources_shown", []))
        texts, names = [], []
        for category in safety.categories:
            if category in shown or category in names:
                continue
            block = self.config.resources.blocks.get(category)
            if block is None:
                logger.warning("reflection S2 category %r has no resource block", category)
                continue
            texts.append(block.text)
            names.append(category)
        if not safety.categories:
            logger.warning("reflection S2 with no category; no resource block appended")
        return texts, names

    def _reply(self, safety: _Safety, draft: Optional[MainOutput], validator_results) -> Dict[str, Any]:
        blocks, shown = self._resource_blocks(safety)
        turn = int(self.state.get("turn", 0)) + 1
        if draft is None:
            failed_rules = sorted({r["rule"] for r in validator_results if not r["passed"]})
            logger.warning("reflection fallback reply sent; failed: %s", ", ".join(failed_rules) or "none")
            state = apply_updates(self.state, StateUpdates(), turn, moves=[Move.ASK], user_text=self.user_text)
            state = record_safety(state, safety.level, safety.categories, shown)
            reply = "\n\n".join([self.config.text(_FALLBACK_ID)] + blocks)
            return self._result(
                safety,
                reply=reply,
                state=state,
                moves=[Move.ASK.value],
                question_intent=None,
                validator_results=validator_results,
                fallback_used=True,
                choices=None,
            )

        state = apply_updates(
            self.state,
            draft.state_updates,
            turn,
            moves=draft.moves,
            question_intent=draft.question_intent,
            activity_mention=draft.activity_mention,
            offered_choices=draft.choices.options if draft.choices else None,
            user_text=self.user_text,
        )
        state = record_safety(state, safety.level, safety.categories, shown)
        return self._result(
            safety,
            reply=compose_reply(draft.body, draft.question, between=blocks),
            state=state,
            moves=[m.value for m in draft.moves],
            question_intent=draft.question_intent,
            validator_results=validator_results,
            fallback_used=False,
            choices=draft.choices.to_dict() if draft.choices else None,
        )

    def _result(self, safety: _Safety, *, crisis: bool = False, **fields) -> Dict[str, Any]:
        calls, cost = self.log.snapshot()
        return dict(
            fields,
            crisis=crisis,
            safety_level=safety.level.value,
            safety_categories=list(safety.categories),
            safety_basis=safety.basis,
            safety_check_failed=safety.failed,
            model_name=self.main_model,
            latency_ms=int((time.monotonic() - self.started) * 1000),
            calls=calls,
            cost_usd=cost,
        )


# ── the public interface ───────────────────────────────────────────────────


def run_turn_without_storage(
    *,
    client,
    config: library.ReflectionConfig,
    state: Dict[str, Any],
    history: Sequence[Mapping[str, Optional[str]]],
    user_text: str,
    first_text: Optional[str] = None,
    safety_check: Optional[SafetyCheck] = None,
    validators: Optional[Mapping[str, validation.Validator]] = None,
    settle_seconds: float = 0.0,
) -> Dict[str, Any]:
    """One turn of the section 5.2 loop with no database phase around it.

    For the eval harness (``reflection_eval/``) and hand-run dev scripts: the
    same retrieval, prompt, schema, safety call, validators, re-run, fallback
    and time budgets as a web turn, on a *state* and *history* the caller
    holds. Nothing is read or written, and the load caps do not apply (they
    protect a web worker). Never call it from a route.

    A main call that outlives its timeout keeps running on the pool;
    *settle_seconds* waits up to that long for it to land, so its usage is in
    the returned ``calls`` (and its spend-ledger line is written) before the
    caller moves on.

    Returns the turn outcome (``reply``, ``state``, ``moves``,
    ``question_intent``, ``validator_results``, ``fallback_used``, the safety
    fields, ``calls``, ``cost_usd``...) plus ``retrieved``: the ids of the
    scenario records the main call was given.
    """
    turn = _Turn(
        client=client,
        config=config,
        state=state,
        history=history,
        user_text=user_text,
        safety_check=safety_check or classify_safety,
        validators=validators,
        first_text=first_text,
    )
    outcome = turn.run()
    deadline = time.monotonic() + max(0.0, settle_seconds)
    while time.monotonic() < deadline and any(
        call["status"] == "in_flight" for call in turn.log.snapshot()[0]
    ):
        time.sleep(0.05)
    calls, cost = turn.log.snapshot()
    retrieved = [record["id"] for record in (turn._context or {}).get("scenarios", [])]
    return dict(outcome, calls=calls, cost_usd=cost, retrieved=retrieved)


def _clean_text(text: Any, field_name: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(
            detail="%s must be a non-empty string" % field_name,
            errors=[{"field": field_name, "code": "empty"}],
        )
    text = text.strip()
    if len(text) > MAX_USER_TEXT_CHARS:
        raise ValidationError(
            detail="%s is longer than %d characters" % (field_name, MAX_USER_TEXT_CHARS),
            errors=[{"field": field_name, "code": "too_long"}],
        )
    return text


def _turn_response(session_id, turn_number: int, outcome: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "session_id": str(session_id),
        "turn_number": turn_number,
        "reply": outcome["reply"],
        "choices": outcome.get("choices"),
        "crisis": bool(outcome.get("crisis")),
        "closed": Move.CLOSE.value in outcome.get("moves", []),
    }


def _run_turn(
    user_id: int,
    session_id: Any,
    user_text: str,
    *,
    client,
    config: library.ReflectionConfig,
    safety_check: Optional[SafetyCheck],
    validators: Optional[Mapping[str, validation.Validator]],
) -> Dict[str, Any]:
    # Read phase -- then end the transaction before any model call.
    session = reflection_repository.get_session_for_user(session_id, user_id)
    if session is None:
        raise NotFoundError(detail="No such conversation.")
    sid = session.id
    state = copy.deepcopy(session.state)
    last = reflection_repository.last_turn_number(sid)
    turn_number = 1 if last is None else last + 1
    state["turn"] = turn_number - 1
    recent = reflection_repository.list_turns(sid, limit=prompting.MAX_HISTORY_TURNS)
    history = [{"user_text": t.user_text, "reply": t.reply} for t in recent]
    # The person's first words, once they have scrolled out of the bounded
    # history: the entry context keeps them (spec 7.1).
    first_text = None
    first = reflection_repository.first_user_turn(sid)
    if first is not None and (not recent or first[0] < recent[0].turn_number):
        first_text = first[1][: prompting.MAX_HISTORY_MESSAGE_CHARS]
    reflection_repository.commit()

    outcome = _Turn(
        client=client,
        config=config,
        state=state,
        history=history,
        user_text=user_text,
        safety_check=safety_check or classify_safety,
        validators=validators,
        first_text=first_text,
    ).run()

    # Write phase.
    session = reflection_repository.get_session_for_user(sid, user_id)
    if session is None:
        raise NotFoundError(detail="No such conversation.")
    try:
        row = reflection_repository.record_turn(
            session,
            turn_number=turn_number,
            user_text=user_text,
            reply=outcome["reply"],
            state=outcome["state"],
            moves=outcome["moves"],
            question_intent=outcome["question_intent"],
            validator_results=outcome["validator_results"],
            safety_level=outcome["safety_level"],
            safety_categories=outcome["safety_categories"],
            safety_basis=outcome["safety_basis"],
            safety_check_failed=outcome["safety_check_failed"],
            model_name=outcome["model_name"],
            latency_ms=outcome["latency_ms"],
            consecutive_asks=outcome["state"].get("consecutive_asks", 0),
            fallback_used=outcome["fallback_used"],
            calls=outcome["calls"],
            cost_usd=outcome["cost_usd"],
        )
        reflection_repository.commit()
    except IntegrityError:
        reflection_repository.rollback()
        raise ConflictError(
            detail="Another message in this conversation is still being answered.",
            errors=[{"field": "session_id", "code": "turn_in_progress"}],
        )
    return _turn_response(sid, row.turn_number, outcome)


def start_session(
    user_id: int,
    entry_id: Optional[str],
    first_text: Optional[str],
    *,
    safety_check: Optional[SafetyCheck] = None,
    validators: Optional[Mapping[str, validation.Validator]] = None,
) -> Dict[str, Any]:
    """Open a conversation (spec 9.2).

    With *first_text*, it is answered as turn 1 through the full loop. With only
    an entry, the entry's opener (``opener.<entry>``) is recorded as turn 0 and
    returned, with no model call.

    Raises:
        ValidationError: unknown entry, or neither an entry nor any text.
        LLMProviderUnavailable: no provider; raised before anything is written.
        ReflectionDailyLimitError: (with text) today's turns are used up.
        ReflectionBusyError: (with text) every turn slot in this worker is taken.
    """
    entry = parse_enum(EntryId, entry_id) if entry_id is not None else None
    if entry_id is not None and entry is None:
        raise ValidationError(
            detail="entry_id is not a Guided Entry", errors=[{"field": "entry_id", "code": "unknown_entry"}]
        )
    text = None
    if first_text is not None and (not isinstance(first_text, str) or first_text.strip()):
        text = _clean_text(first_text, "first_text")
    if entry is None and text is None:
        raise ValidationError(
            detail="Pick an entry or say what is on your mind.",
            errors=[{"field": "entry_id", "code": "entry_or_text_required"}],
        )

    client = llm.get_structured_llm()
    config = current_config()

    if text is None:
        # A label-only start makes no model call: no slot, and not counted.
        return _open_session(user_id, entry, None, client, config, safety_check, validators)
    _check_daily_cap(user_id)
    with _turn_slot():
        return _open_session(user_id, entry, text, client, config, safety_check, validators)


def _open_session(user_id, entry, text, client, config, safety_check, validators) -> Dict[str, Any]:
    session = reflection_repository.create_session(user_id, entry.value if entry else None)
    state = new_state(str(session.id), entry.value if entry else None)

    if text is None:
        opener = config.text("opener.%s" % entry.value)
        state = apply_updates(state, StateUpdates(), 0, moves=[Move.ASK], question_intent=_OPENER_INTENT)
        reflection_repository.record_turn(
            session,
            turn_number=0,
            user_text=None,
            reply=opener,
            state=state,
            moves=[Move.ASK.value],
            question_intent=_OPENER_INTENT,
            consecutive_asks=state["consecutive_asks"],
        )
        sid = session.id
        reflection_repository.commit()
        return {
            "session_id": str(sid),
            "entry_id": entry.value,
            "turn": _turn_response(sid, 0, {"reply": opener, "moves": [Move.ASK.value]}),
        }

    session.state = state
    sid = session.id
    reflection_repository.commit()
    turn = _run_turn(
        user_id,
        sid,
        text,
        client=client,
        config=config,
        safety_check=safety_check,
        validators=validators,
    )
    return {"session_id": str(sid), "entry_id": entry.value if entry else None, "turn": turn}


def take_turn(
    user_id: int,
    session_id: Any,
    user_text: Any,
    *,
    safety_check: Optional[SafetyCheck] = None,
    validators: Optional[Mapping[str, validation.Validator]] = None,
) -> Dict[str, Any]:
    """Answer one message in an existing conversation (spec 5.2).

    Raises:
        NotFoundError: no such session, or it belongs to another user.
        ValidationError: empty text, or longer than ``MAX_USER_TEXT_CHARS``.
        ConflictError: another turn on this session won the race.
        LLMProviderUnavailable: no provider; raised before anything is written.
        ReflectionDailyLimitError: today's turns are used up; nothing written.
        ReflectionBusyError: every turn slot in this worker is taken; nothing written.
    """
    text = _clean_text(user_text, "text")
    client = llm.get_structured_llm()
    config = current_config()
    _check_daily_cap(user_id)
    with _turn_slot():
        return _run_turn(
            user_id,
            session_id,
            text,
            client=client,
            config=config,
            safety_check=safety_check,
            validators=validators,
        )

"""The D3 spend ledger: a hard cap on live model spend during development.

Decision D3 (Sebastian, 2026-12-07): every live structured call made while
building and evaluating the Reflection Engine goes through a ledger file that
lives OUTSIDE the repo. The cap through M4 is $40.

Switched on by two variables, read per call to :func:`ledger_from_env`:

* ``SOLVERAH_LLM_SPEND_LEDGER`` -- the JSONL file. Unset means no ledger, which
  is production (the Reflection flag is off there anyway).
* ``SOLVERAH_LLM_SPEND_CAP_USD`` -- the cap. REQUIRED when the path is set: a
  ledger with no cap fails closed (:class:`SpendLedgerMisconfigured`).

How one call goes through it:

1. :meth:`SpendLedger.reserve`, under the file lock: read every line, compute
   the total, and refuse (:class:`SpendCapReached`) if the total plus this
   call's worst-case estimate would exceed the cap. Otherwise append a
   ``reserve`` line holding the estimate.
2. The call is sent.
3. :meth:`SpendLedger.settle`, under the lock: append a ``call`` line with the
   timestamp, model, role, usage and cost.

The total is the sum of every ``call`` line's cost plus the estimate of every
reservation with no ``call`` line yet. So two calls racing for the last dollars
cannot both pass the check -- the first one's reservation is already counted
when the second one reads -- and a process killed mid-call leaves its
reservation counted (conservative: it over-counts, never under-counts).

A line that does not parse fails closed (every later call is refused) rather
than being skipped: a ledger that cannot be read cannot bound anything.

The lock is a byte-range lock on ``<ledger>.lock`` (``msvcrt`` on Windows,
``fcntl`` elsewhere), plus a process-local mutex. Standard library only.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

from .pricing import CACHE_WRITE_MULTIPLIER, price_row
from .structured import Usage

__all__ = [
    "CAP_VAR",
    "LEDGER_PATH_VAR",
    "Reservation",
    "SpendCapReached",
    "SpendLedger",
    "SpendLedgerMisconfigured",
    "SpendLedgerRefusal",
    "estimate_input_tokens",
    "ledger_from_env",
    "worst_case_cost_usd",
]

logger = logging.getLogger("solverah.llm.spend")

LEDGER_PATH_VAR = "SOLVERAH_LLM_SPEND_LEDGER"
CAP_VAR = "SOLVERAH_LLM_SPEND_CAP_USD"

#: ASSUMPTION (wave 2): characters per input token for the worst-case estimate.
#: English prose runs about 4 and JSON about 3; 2 over-estimates on purpose.
_CHARS_PER_TOKEN_WORST = 2
#: ASSUMPTION (wave 2): per-message framing tokens, also generous.
_TOKENS_PER_MESSAGE = 16

_LOCK_TIMEOUT_SECONDS = 30.0
_QUANTUM = Decimal("0.000001")
_PER = Decimal(1_000_000)

PathLike = Union[str, Path]

#: One mutex for the whole process: threads of one process take it before the
#: file lock, so they queue here instead of spinning on the file.
_process_lock = threading.Lock()


class SpendLedgerRefusal(RuntimeError):
    """The ledger refused a call before it was sent (nothing was spent).

    A ``RuntimeError``, not ``LLMProviderUnavailable``: a refusal inside a turn
    is a failed attempt like any provider error, never a 503 halfway through.
    """


class SpendCapReached(SpendLedgerRefusal):
    """The recorded total plus this call's worst case would exceed the cap."""

    def __init__(self, total: Decimal, estimate: Decimal, cap: Decimal) -> None:
        super().__init__(
            "spend cap reached: recorded $%s + this call's worst case $%s > cap $%s"
            % (total, estimate, cap)
        )
        self.total = total
        self.estimate = estimate
        self.cap = cap


class SpendLedgerMisconfigured(ValueError):
    """The ledger path is set but the cap is missing or not a positive amount."""


@dataclass(frozen=True)
class Reservation:
    """One call's place in the ledger between its check and its record."""

    id: str
    model: str
    role: Optional[str]
    estimate_usd: Decimal


def estimate_input_tokens(texts: List[str]) -> int:
    """A deliberately high token count for *texts* (each one a message or a schema)."""
    chars = sum(len(text) for text in texts)
    return -(-chars // _CHARS_PER_TOKEN_WORST) + _TOKENS_PER_MESSAGE * len(texts)


def worst_case_cost_usd(model: str, input_tokens: int, max_output_tokens: int) -> Optional[Decimal]:
    """Every input token written to the cache (the dearest input rate) and every
    allowed output token used, or ``None`` if unpriced."""
    prices = price_row(model)
    if prices is None:
        return None
    input_price, _cached, output_price = prices
    cost = (
        Decimal(input_tokens) * input_price * CACHE_WRITE_MULTIPLIER
        + Decimal(max_output_tokens) * output_price
    ) / _PER
    return cost.quantize(_QUANTUM)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


@contextmanager
def _file_lock(lock_path: Path, timeout: float) -> Iterator[None]:
    """An exclusive lock on byte 0 of *lock_path*, held for the block."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout
            while True:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise SpendLedgerRefusal("could not lock the spend ledger within %.0f s" % timeout)
                    time.sleep(0.01)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:  # pragma: no cover - exercised on the Linux runner
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class SpendLedger:
    """An append-only JSONL file and the cap it enforces."""

    def __init__(self, path: PathLike, cap_usd: Decimal, *, lock_timeout: float = _LOCK_TIMEOUT_SECONDS) -> None:
        self.path = Path(path)
        self.cap_usd = Decimal(cap_usd)
        self._lock_path = self.path.with_name(self.path.name + ".lock")
        self._lock_timeout = lock_timeout

    # -- locking and file access ---------------------------------------------

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with _process_lock:
            with _file_lock(self._lock_path, self._lock_timeout):
                yield

    def _read_lines(self) -> List[Dict[str, Any]]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                raw_lines = handle.readlines()
        except FileNotFoundError:
            return []
        lines = []
        for number, raw in enumerate(raw_lines, start=1):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
            except ValueError as exc:
                raise SpendLedgerRefusal(
                    "spend ledger %s line %d does not parse; fix it by hand" % (self.path, number)
                ) from exc
            if not isinstance(line, dict):
                raise SpendLedgerRefusal("spend ledger %s line %d is not an object" % (self.path, number))
            lines.append(line)
        return lines

    def _append(self, line: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    @staticmethod
    def _amount(line: Dict[str, Any], key: str) -> Decimal:
        try:
            return Decimal(str(line.get(key) or "0"))
        except InvalidOperation as exc:
            raise SpendLedgerRefusal("spend ledger line %r has a bad %s" % (line.get("id"), key)) from exc

    def _total(self, lines: List[Dict[str, Any]]) -> Decimal:
        settled = {line.get("id") for line in lines if line.get("kind") == "call"}
        total = Decimal("0")
        for line in lines:
            if line.get("kind") == "call":
                total += self._amount(line, "cost_usd")
            elif line.get("kind") == "reserve" and line.get("id") not in settled:
                total += self._amount(line, "estimate_usd")
        return total

    # -- the public surface ----------------------------------------------------

    def total(self) -> Decimal:
        """Settled cost plus open reservations, as the next check would see it."""
        with self._locked():
            return self._total(self._read_lines())

    def summary(self) -> Dict[str, Any]:
        """Totals for a report: settled calls, their cost, open reservations, the cap."""
        with self._locked():
            lines = self._read_lines()
            settled_ids = {line.get("id") for line in lines if line.get("kind") == "call"}
            calls = [line for line in lines if line.get("kind") == "call"]
            open_reservations = [
                line for line in lines if line.get("kind") == "reserve" and line.get("id") not in settled_ids
            ]
            return {
                "calls": len(calls),
                "settled_usd": sum((self._amount(line, "cost_usd") for line in calls), Decimal("0")),
                "open_reservations": len(open_reservations),
                "total_usd": self._total(lines),
                "cap_usd": self.cap_usd,
            }

    def reserve(self, *, model: str, estimate_usd: Decimal, role: Optional[str] = None) -> Reservation:
        """Check the cap and hold *estimate_usd* for one call.

        Raises:
            SpendCapReached: the total plus *estimate_usd* would exceed the cap.
            SpendLedgerRefusal: the ledger cannot be read or locked.
        """
        estimate = Decimal(estimate_usd).quantize(_QUANTUM)
        with self._locked():
            total = self._total(self._read_lines())
            if total + estimate > self.cap_usd:
                logger.warning(
                    "spend ledger refused a %s call: total $%s + worst case $%s > cap $%s",
                    model, total, estimate, self.cap_usd,
                )
                raise SpendCapReached(total, estimate, self.cap_usd)
            reservation = Reservation(id=uuid.uuid4().hex, model=model, role=role, estimate_usd=estimate)
            self._append(
                {
                    "ts": _now(),
                    "kind": "reserve",
                    "id": reservation.id,
                    "model": model,
                    "role": role,
                    "estimate_usd": str(estimate),
                }
            )
        return reservation

    def settle(
        self,
        reservation: Reservation,
        *,
        cost_usd: Decimal,
        usage: Optional[Usage] = None,
        served_model: Optional[str] = None,
        status: str = "ok",
        error: Optional[str] = None,
        cost_basis: str = "usage",
    ) -> None:
        """Record what the reserved call actually cost; its reservation stops counting."""
        with self._locked():
            self._append(
                {
                    "ts": _now(),
                    "kind": "call",
                    "id": reservation.id,
                    "model": reservation.model,
                    "served_model": served_model,
                    "role": reservation.role,
                    "status": status,
                    "error": error,
                    "usage": usage.to_dict() if usage is not None else None,
                    "cost_usd": str(Decimal(cost_usd).quantize(_QUANTUM)),
                    "cost_basis": cost_basis,
                }
            )


def ledger_from_env() -> Optional[SpendLedger]:
    """The ledger named by ``SOLVERAH_LLM_SPEND_LEDGER``, or ``None`` when unset.

    Raises:
        SpendLedgerMisconfigured: the path is set and the cap is missing, not a
            number, or not positive.
    """
    path = (os.environ.get(LEDGER_PATH_VAR) or "").strip()
    if not path:
        return None
    raw_cap = (os.environ.get(CAP_VAR) or "").strip()
    try:
        cap = Decimal(raw_cap)
    except InvalidOperation:
        cap = None
    if cap is None or not cap.is_finite() or cap <= 0:
        raise SpendLedgerMisconfigured(
            "%s is set, so %s must be a positive amount (got %r)" % (LEDGER_PATH_VAR, CAP_VAR, raw_cap)
        )
    return SpendLedger(path, cap)

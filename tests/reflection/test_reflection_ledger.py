"""The D3 spend ledger: refuse at the cap, record after the call, no races.

Every ledger lives in ``tmp_path``; the SDK is a stub; nothing reaches a network.
"""

from __future__ import annotations

import json
import threading
from decimal import Decimal
from types import SimpleNamespace

import pytest

from solverah.infra import llm
from solverah.infra.llm import spend_ledger
from solverah.infra.llm.openai_structured import STRUCTURED_MAX_OUTPUT_TOKENS, OpenAIStructuredLLM
from solverah.infra.llm.spend_ledger import (
    SpendCapReached,
    SpendLedger,
    SpendLedgerRefusal,
    ledger_from_env,
    worst_case_cost_usd,
)
from solverah.infra.llm.structured import Usage

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["a"],
    "properties": {"a": {"type": "string"}},
}
MESSAGES = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}]


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _response():
    return SimpleNamespace(
        status="completed",
        incomplete_details=None,
        output=[],
        output_text='{"a": "x"}',
        model="gpt-6-luna",
        usage=SimpleNamespace(
            input_tokens=1000,
            input_tokens_details=SimpleNamespace(cached_tokens=0),
            output_tokens=200,
            output_tokens_details=SimpleNamespace(reasoning_tokens=0),
        ),
    )


class StubSDK:
    def __init__(self, answer=None):
        self.answer = answer
        self.sent = 0
        self.responses = self

    def create(self, **kwargs):
        self.sent += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer if self.answer is not None else _response()


class HTTPError(Exception):
    def __init__(self, status_code):
        super().__init__("http %d" % status_code)
        self.status_code = status_code


# ── the ledger on its own ──────────────────────────────────────────────────


def test_an_empty_ledger_totals_zero(tmp_path):
    assert SpendLedger(tmp_path / "l.jsonl", Decimal("1")).total() == Decimal("0")


def test_a_reservation_counts_until_it_is_settled_with_the_real_cost(tmp_path):
    ledger = SpendLedger(tmp_path / "sub" / "l.jsonl", Decimal("1"))  # creates the directory
    held = ledger.reserve(model="gpt-6-luna", estimate_usd=Decimal("0.30"), role="main")
    assert ledger.total() == Decimal("0.30")
    ledger.settle(held, cost_usd=Decimal("0.01"), usage=Usage(input_tokens=5, output_tokens=1))
    assert ledger.total() == Decimal("0.01")
    reserve, call = _lines(ledger.path)
    assert reserve["kind"] == "reserve" and reserve["role"] == "main"
    assert call["kind"] == "call" and call["id"] == reserve["id"]
    assert call["model"] == "gpt-6-luna" and call["role"] == "main" and call["ts"]
    assert call["usage"]["input_tokens"] == 5 and call["cost_usd"] == "0.010000"


def test_a_call_that_would_pass_the_cap_is_refused_and_nothing_is_appended(tmp_path):
    ledger = SpendLedger(tmp_path / "l.jsonl", Decimal("1.00"))
    ledger.settle(ledger.reserve(model="m", estimate_usd=Decimal("0.90")), cost_usd=Decimal("0.90"))
    before = ledger.path.read_text(encoding="utf-8")
    with pytest.raises(SpendCapReached) as info:
        ledger.reserve(model="m", estimate_usd=Decimal("0.11"))
    assert info.value.total == Decimal("0.90") and info.value.cap == Decimal("1.00")
    assert ledger.path.read_text(encoding="utf-8") == before
    # Exactly reaching the cap is allowed; only exceeding it is refused.
    ledger.reserve(model="m", estimate_usd=Decimal("0.10"))


def test_an_open_reservation_blocks_a_second_call_from_spending_the_same_dollars(tmp_path):
    ledger = SpendLedger(tmp_path / "l.jsonl", Decimal("1.00"))
    ledger.reserve(model="m", estimate_usd=Decimal("0.60"))  # in flight, never settled
    with pytest.raises(SpendCapReached):
        ledger.reserve(model="m", estimate_usd=Decimal("0.60"))


def test_a_line_that_does_not_parse_fails_closed(tmp_path):
    path = tmp_path / "l.jsonl"
    path.write_text('{"kind": "call", "cost_usd": "0.1", "id": "a"}\n{not json\n', encoding="utf-8")
    with pytest.raises(SpendLedgerRefusal, match="line 2"):
        SpendLedger(path, Decimal("40")).reserve(model="m", estimate_usd=Decimal("0.01"))


def test_concurrent_calls_never_overspend_and_every_line_survives(tmp_path):
    """20 threads race for a cap that fits exactly 10 reservations."""
    ledger = SpendLedger(tmp_path / "l.jsonl", Decimal("1.00"))
    start = threading.Barrier(20)
    outcomes = []

    def worker():
        start.wait()
        try:
            held = ledger.reserve(model="m", estimate_usd=Decimal("0.10"))
        except SpendCapReached:
            outcomes.append("refused")
            return
        ledger.settle(held, cost_usd=Decimal("0.10"))
        outcomes.append("ok")

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("ok") == 10 and outcomes.count("refused") == 10
    lines = _lines(ledger.path)  # every line parses: no interleaved writes
    assert len(lines) == 20
    assert ledger.total() == Decimal("1.00")


_WORKER = """
import sys
from decimal import Decimal
from solverah.infra.llm.spend_ledger import SpendCapReached, SpendLedger
ledger = SpendLedger(sys.argv[1], Decimal("1.00"))
ok = 0
for _ in range(5):
    try:
        held = ledger.reserve(model="m", estimate_usd=Decimal("0.10"))
    except SpendCapReached:
        continue
    ledger.settle(held, cost_usd=Decimal("0.10"))
    ok += 1
print(ok)
"""


def test_concurrent_processes_share_the_file_lock(tmp_path):
    """Four processes, five calls each, a cap that fits ten: the file lock, not
    the in-process mutex, is what holds the total."""
    import os
    import subprocess
    import sys

    path = tmp_path / "l.jsonl"
    from pathlib import Path

    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    procs = [
        subprocess.Popen([sys.executable, "-c", _WORKER, str(path)], stdout=subprocess.PIPE, env=env)
        for _ in range(4)
    ]
    granted = sum(int(proc.communicate(timeout=60)[0].strip()) for proc in procs)
    assert granted == 10
    assert len(_lines(path)) == 20
    assert SpendLedger(path, Decimal("1.00")).total() == Decimal("1.00")


def test_worst_case_uses_the_cache_write_input_price_and_the_whole_output_ceiling():
    # 1,000 in, all written to the cache @ $2.00/M x 1.25 + 4,096 out @ $10.00/M
    assert worst_case_cost_usd("gpt-6.2-sol", 1000, 4096) == Decimal("0.043460")
    assert worst_case_cost_usd("unpriced-model", 1000, 4096) is None


def test_ledger_from_env_is_off_when_the_path_is_unset(monkeypatch):
    monkeypatch.delenv(spend_ledger.LEDGER_PATH_VAR, raising=False)
    monkeypatch.setenv(spend_ledger.CAP_VAR, "40")
    assert ledger_from_env() is None


# ── the adapter through the ledger ─────────────────────────────────────────


def _adapter(tmp_path, cap="40", answer=None):
    ledger = SpendLedger(tmp_path / "l.jsonl", Decimal(cap))
    sdk = StubSDK(answer)
    return OpenAIStructuredLLM(api_key="k", client=sdk, ledger=ledger), ledger, sdk


def test_every_adapter_call_is_reserved_then_recorded_with_role_usage_and_cost(tmp_path):
    adapter, ledger, sdk = _adapter(tmp_path)
    with llm.call_role("safety"):
        adapter.complete_json(MESSAGES, SCHEMA, "gpt-6-luna", 5.0, "none")
    reserve, call = _lines(ledger.path)
    assert reserve["role"] == call["role"] == "safety"
    assert Decimal(reserve["estimate_usd"]) >= Decimal(STRUCTURED_MAX_OUTPUT_TOKENS) * Decimal("0.50") / 1_000_000
    # 1,000 in @ $0.10/M + 200 out @ $0.50/M
    assert call["cost_usd"] == "0.000200" and call["cost_basis"] == "usage"
    assert call["usage"] == {"input_tokens": 1000, "cached_input_tokens": 0, "cache_write_tokens": 0,
                             "output_tokens": 200, "reasoning_tokens": 0}
    assert call["served_model"] == "gpt-6-luna" and call["status"] == "ok"
    assert ledger.total() == Decimal("0.000200")


def test_a_call_over_the_cap_is_never_sent(tmp_path):
    adapter, ledger, sdk = _adapter(tmp_path, cap="0.001")
    with pytest.raises(SpendCapReached):
        adapter.complete_json(MESSAGES, SCHEMA, "gpt-6.2-sol", 5.0, "low")
    assert sdk.sent == 0
    assert not ledger.path.exists()


def test_an_unpriced_model_is_refused_while_the_ledger_is_on(tmp_path):
    adapter, _ledger, sdk = _adapter(tmp_path)
    with pytest.raises(SpendLedgerRefusal, match="no price"):
        adapter.complete_json(MESSAGES, SCHEMA, "some-new-model", 5.0)
    assert sdk.sent == 0


def test_a_rejected_call_costs_nothing_and_a_timeout_keeps_the_worst_case(tmp_path):
    adapter, ledger, _sdk = _adapter(tmp_path, answer=HTTPError(400))
    with pytest.raises(HTTPError):
        adapter.complete_json(MESSAGES, SCHEMA, "gpt-6-luna", 5.0)
    rejected = _lines(ledger.path)[-1]
    assert rejected["status"] == "error" and rejected["error"] == "HTTPError"
    assert rejected["cost_usd"] == "0.000000" and rejected["cost_basis"] == "rejected_not_billed"

    adapter, ledger, _sdk = _adapter(tmp_path / "t", answer=TimeoutError("slow"))
    with pytest.raises(TimeoutError):
        adapter.complete_json(MESSAGES, SCHEMA, "gpt-6-luna", 5.0)
    reserve, timed_out = _lines(ledger.path)
    assert timed_out["cost_usd"] == reserve["estimate_usd"]
    assert timed_out["cost_basis"] == "worst_case_on_error"


def test_a_bad_body_is_still_recorded_before_the_error(tmp_path):
    bad = _response()
    bad.output_text = "not json"
    adapter, ledger, _sdk = _adapter(tmp_path, answer=bad)
    with pytest.raises(Exception):
        adapter.complete_json(MESSAGES, SCHEMA, "gpt-6-luna", 5.0)
    assert _lines(ledger.path)[-1]["cost_usd"] == "0.000200"

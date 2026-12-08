"""The Reflection Engine through its HTTP API, on a fake model provider.

Every endpoint has its happy path, its error paths and the section 5.2 branches
(S3, S2, validator re-run, fallback, failed safety call). The provider is
replaced at the client boundary (``solverah.infra.llm.get_structured_llm``); no
test reads a key or reaches a network.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from decimal import Decimal

import pytest

from reflection_support import (
    BLOCK_TEXT,
    CRISIS_TEXT,
    FALLBACK_TEXT,
    OPENER_GE4,
    level,
    main_output,
    safety_checker,
    write_data_files,
)
from solverah.domain.reflection import library, validation
from solverah.infra.llm import FakeStructuredLLM, Usage
from solverah.repositories import reflection_repository
from solverah.services import reflection_service

SESSIONS = "/api/v1/reflection/sessions"

# Captured before any test patches them.
REAL_CLASSIFIER = reflection_service.classify_safety
from solverah.infra import llm as _llm  # noqa: E402

REAL_SEAM = _llm.get_structured_llm
PASSWORD = "Strongpass1!"


def _noop(*_args, **_kwargs):
    return None


def _login(client, monkeypatch, email):
    """Register, confirm and log in; return the CSRF header."""
    from app import app
    from model import User, db

    monkeypatch.setattr("solverah.infra.email.send_confirmation_email", _noop)
    monkeypatch.setattr("solverah.services.audit.log_audit_event", _noop)
    client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": PASSWORD, "name": "Refl User",
              "role": "job-seeker", "terms_accepted": True},
    )
    with app.app_context():
        user = User.query.filter_by(email=email).first()
        user.email_confirmed = True
        user.confirmation_token = None
        db.session.commit()
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200
    return {"X-CSRF-TOKEN": resp.get_json()["csrfToken"]}


# Rows are read through `reflection_repository`, the conversation tables' only
# sanctioned access path (the D-01 guard, tests/test_employer_visibility.py).


def _user_id(email="refl@example.com"):
    from app import app
    from model import User

    with app.app_context():
        return User.query.filter_by(email=email).one().id


def _turns(session_id):
    from app import app
    from model import db

    with app.app_context():
        rows = reflection_repository.list_turns(uuid.UUID(session_id))
        db.session.expunge_all()
        return rows


def _session_row(session_id, email="refl@example.com"):
    from app import app
    from model import db

    user_id = _user_id(email)
    with app.app_context():
        row = reflection_repository.get_session_for_user(session_id, user_id)
        db.session.expunge_all()
        return row


class Engine:
    """Installs the fakes: provider, data files, safety classifier, validators."""

    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch = monkeypatch
        monkeypatch.setenv(reflection_service.ENABLED_VAR, "1")
        monkeypatch.delenv("SOLVERAH_REFLECTION_MODEL", raising=False)
        monkeypatch.delenv("SOLVERAH_REFLECTION_SAFETY_MODEL", raising=False)
        self.config = library.load_config(write_data_files(tmp_path / "data"))
        monkeypatch.setattr(reflection_service, "current_config", lambda: self.config)
        self.main = None
        self.safety = None

    def script(self, main, safety=None, usage=Usage(input_tokens=1000, cached_input_tokens=0, output_tokens=200)):
        self.main = FakeStructuredLLM(script=main, usage=usage)
        self.monkeypatch.setattr("solverah.infra.llm.get_structured_llm", lambda: self.main)
        self.safety = safety_checker(safety if safety is not None else (lambda call: level("S0")))
        self.monkeypatch.setattr(reflection_service, "classify_safety", self.safety)
        return self

    def validators(self, mapping):
        self.monkeypatch.setattr(validation, "REGISTRY", mapping)


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    return Engine(monkeypatch, tmp_path)


@pytest.fixture()
def headers(client, monkeypatch):
    return _login(client, monkeypatch, "refl@example.com")


def _start(client, headers, **body):
    return client.post(SESSIONS, json=body, headers=headers)


def _say(client, headers, session_id, text):
    return client.post("%s/%s/turns" % (SESSIONS, session_id), json={"text": text}, headers=headers)


# ── switch, auth, provider ─────────────────────────────────────────────────


def test_both_routes_are_404_while_switched_off(client, headers, monkeypatch):
    monkeypatch.delenv(reflection_service.ENABLED_VAR, raising=False)
    assert _start(client, headers, entry_id="ge4").status_code == 404
    assert _say(client, headers, uuid.uuid4(), "hello").status_code == 404


def test_switched_off_is_404_even_unauthenticated(client, monkeypatch):
    monkeypatch.setenv(reflection_service.ENABLED_VAR, "0")
    assert client.post(SESSIONS, json={"entry_id": "ge4"}).status_code == 404


def test_switched_on_requires_authentication(client, engine):
    assert client.post(SESSIONS, json={"entry_id": "ge4"}).status_code == 401


def test_no_provider_is_a_typed_503_and_writes_nothing(client, headers, engine):
    from app import app

    resp = _start(client, headers, entry_id="ge4", first_text="My manager stopped inviting me.")
    assert resp.status_code == 503
    assert resp.get_json()["type"].endswith("/provider_unavailable")
    user_id = _user_id()
    with app.app_context():
        assert reflection_repository.export_for_user(user_id) == []


def test_switched_off_a_malformed_body_is_still_422(client, monkeypatch):
    """The enforced schema runs before the switch: a malformed body is 422 even
    while the feature is off (and unauthenticated), a well-formed one 404."""
    monkeypatch.delenv(reflection_service.ENABLED_VAR, raising=False)
    assert client.post(SESSIONS, json={"entry_id": "ge9"}).status_code == 422
    assert client.post("%s/%s/turns" % (SESSIONS, uuid.uuid4()), json={"text": ""}).status_code == 422
    assert client.post(SESSIONS, json={"entry_id": "ge4"}).status_code == 404


@pytest.fixture()
def enforcing(client):
    """The test client with the TESTING rate-limit exemption off (the
    ``tests/test_rate_limits.py`` pattern), storage reset on both sides."""
    from app import app
    from solverah.extensions import limiter

    limiter.reset()
    app.config["TESTING"] = False
    try:
        yield client
    finally:
        app.config["TESTING"] = True
        limiter.reset()


def test_both_routes_share_one_rate_limit_bucket(enforcing, monkeypatch):
    """S5: 30 a minute across the two routes together, not 30 each."""
    from solverah.api.v1 import reflection as reflection_routes

    assert reflection_routes.REFLECTION_LIMIT == "30 per minute;500 per day"
    monkeypatch.delenv(reflection_service.ENABLED_VAR, raising=False)  # cheap 404s
    statuses = []
    for i in range(31):
        if i % 2:
            resp = enforcing.post("%s/%s/turns" % (SESSIONS, uuid.uuid4()), json={"text": "hi"})
        else:
            resp = enforcing.post(SESSIONS, json={"entry_id": "ge4"})
        statuses.append(resp.status_code)
    assert statuses[:30] == [404] * 30
    assert statuses[30] == 429


def test_no_provider_on_a_turn_is_a_503(client, headers, engine):
    engine.script([])
    session_id = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    engine.monkeypatch.setattr("solverah.infra.llm.get_structured_llm", REAL_SEAM)  # no adapter
    assert _say(client, headers, session_id, "hello").status_code == 503
    assert len(_turns(session_id)) == 1


# ── starting ───────────────────────────────────────────────────────────────


def test_a_label_only_start_returns_the_opener_as_turn_0(client, headers, engine):
    engine.script([])
    resp = _start(client, headers, entry_id="ge4")
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["entry_id"] == "ge4"
    assert body["turn"] == {"session_id": body["session_id"], "turn_number": 0, "reply": OPENER_GE4,
                            "choices": None, "crisis": False, "closed": False}
    assert engine.main.calls == []
    (row,) = _turns(body["session_id"])
    assert row.user_text is None and row.question_intent == "open_situation"
    assert row.state_snapshot["asked_intents"] == ["open_situation"]
    assert row.cost_usd is None and row.calls == []


@pytest.mark.parametrize(
    "body", [{}, {"entry_id": None, "first_text": "   "}, {"entry_id": "ge9"}, {"first_text": "x" * 4001}]
)
def test_a_start_needs_a_known_entry_or_some_text(client, headers, engine, body):
    engine.script([])
    assert _start(client, headers, **body).status_code == 422


def test_a_start_with_text_answers_it_as_turn_1(client, headers, engine):
    engine.script([main_output("You were left off the updates.", "When did that start?",
                               ["reflect", "ask"], question_intent="when_started",
                               evidence=[{"text": "left off the updates", "category": "observed", "source": "self"}])])
    resp = _start(client, headers, first_text="I've been left off the leadership updates.")
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["entry_id"] is None
    assert body["turn"]["turn_number"] == 1
    assert body["turn"]["reply"] == "You were left off the updates.\n\nWhen did that start?"
    session = _session_row(body["session_id"])
    assert session.state["evidence"][0]["id"] == "ev1"


# ── the scripted conversation (M1 done-when) ───────────────────────────────


def test_a_scripted_conversation_runs_end_to_end_and_snapshots_every_turn(client, headers, engine):
    engine.script(
        [
            main_output("You're no longer in the project updates.", "What changed first?",
                        ["reflect", "ask"], question_intent="what_changed",
                        evidence=[{"text": "no longer invited to project updates",
                                   "category": "observed", "source": "self"}],
                        scenario_hypotheses=[{"scenario_id": "E4-03", "weight": 0.6}]),
            main_output("", "Has your manager said anything about it?", ["ask"],
                        question_intent="what_communicated",
                        evidence=[{"text": "manager said the meeting was trimmed",
                                   "category": "reported", "source": "manager"}],
                        answered_topics=["what_changed"]),
            main_output("Your manager trimmed the meeting; what that means for you is not known yet. "
                        "One place to start: ask how updates will reach you now.", None,
                        ["reflect", "guide"], reflection_status="presented",
                        user_intent="wants_guidance"),
            main_output("Thanks for talking it through.", None, ["close"], user_intent="wants_stop"),
        ],
        safety=[level("S0"), level("S1"), level("S0"), level("S0")],
    )
    start = _start(client, headers, entry_id="ge4").get_json()
    sid = start["session_id"]
    replies = [
        _say(client, headers, sid, "I stopped getting invited to the leadership updates."),
        _say(client, headers, sid, "My manager said the meeting was trimmed."),
        _say(client, headers, sid, "What should I do?"),
        _say(client, headers, sid, "That's all, thanks."),
    ]
    assert [r.status_code for r in replies] == [200] * 4
    assert [r.get_json()["turn_number"] for r in replies] == [1, 2, 3, 4]
    assert replies[3].get_json()["closed"] is True

    rows = _turns(sid)
    assert [r.turn_number for r in rows] == [0, 1, 2, 3, 4]
    assert [r.moves for r in rows] == [["ask"], ["reflect", "ask"], ["ask"], ["reflect", "guide"], ["close"]]
    assert [r.consecutive_asks for r in rows] == [1, 2, 3, 0, 0]
    assert [r.safety_level for r in rows] == [None, "S0", "S1", "S0", "S0"]
    assert rows[1].user_text == "I stopped getting invited to the leadership updates."

    final = rows[-1].state_snapshot
    assert [(e["id"], e["category"], e["source"]) for e in final["evidence"]] == [
        ("ev1", "observed", "self"), ("ev2", "reported", "manager")]
    assert final["asked_intents"] == ["open_situation", "what_changed", "what_communicated"]
    assert final["reflection"] == {"status": "presented"}
    assert final["stop_reason"] == "user_stopped"
    assert rows[2].state_snapshot["evidence"] == final["evidence"]  # snapshot per turn
    assert len(rows[1].state_snapshot["evidence"]) == 1
    session = _session_row(sid)
    assert session.state == final and session.stop_reason == "user_stopped"

    # The history reached the model, bounded and in order, with the opener first.
    last_messages = engine.main.calls[-1].messages
    assert {"role": "assistant", "content": OPENER_GE4} in last_messages
    assert last_messages[-1] == {"role": "user", "content": "That's all, thanks."}


def test_each_turn_logs_its_calls_with_usage_and_cost(client, headers, engine):
    engine.script(
        [main_output("Noted.", "What changed?", ["ask"], question_intent="what_changed")],
        safety=[level("S0")],
        usage=Usage(input_tokens=1000, cached_input_tokens=800, output_tokens=200, reasoning_tokens=50),
    )
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "Things are tense.").status_code == 200
    row = _turns(sid)[-1]
    by_role = {c["role"]: c for c in row.calls}
    assert set(by_role) == {"main", "safety"}
    main, safety = by_role["main"], by_role["safety"]
    assert (main["model"], main["reasoning_effort"], main["status"]) == ("gpt-6.2-sol", "low", "ok")
    assert (safety["model"], safety["reasoning_effort"]) == ("gpt-6-luna", "none")
    assert main["input_tokens"] == 1000 and main["cached_input_tokens"] == 800
    assert main["reasoning_tokens"] == 50 and isinstance(main["latency_ms"], int)
    # main: 200 @ 2.00 + 800 @ 0.10 + 200 @ 10.00 per M = 0.0004 + 0.00008 + 0.002
    assert main["cost_usd"] == "0.002480"
    # safety: 300 in @ 0.10 + 20 out @ 0.50 per M = 0.00003 + 0.00001
    assert safety["cost_usd"] == "0.000040"
    assert row.cost_usd == Decimal("0.002520")
    assert row.model_name == "gpt-6.2-sol"
    assert engine.main.calls[0].reasoning_effort == "low"
    assert engine.safety.fake.calls[0].reasoning_effort == "none"


def test_an_unpriced_model_records_cost_none_not_a_crash(client, headers, engine, monkeypatch):
    monkeypatch.setenv("SOLVERAH_REFLECTION_MODEL", "gpt-not-in-the-table")
    engine.script([main_output("Noted.")], safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "Hello.").status_code == 200
    row = _turns(sid)[-1]
    assert row.cost_usd is None
    assert {c["role"]: c["cost_usd"] for c in row.calls}["main"] is None


# ── ownership and races ────────────────────────────────────────────────────


def test_another_users_session_is_404(client, headers, engine, monkeypatch):
    engine.script([])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    other = _login(client, monkeypatch, "other@example.com")
    assert _say(client, other, sid, "hello").status_code == 404
    assert len(_turns(sid)) == 1


def test_an_unknown_session_is_404(client, headers, engine):
    engine.script([])
    assert _say(client, headers, uuid.uuid4(), "hello").status_code == 404


def test_a_turn_that_loses_the_race_is_409_and_writes_nothing(client, headers, engine, monkeypatch):
    engine.script([main_output("A."), main_output("B.")], safety=[level("S0"), level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "first").status_code == 200
    # Simulate a racing turn: this one read the state before the other wrote turn 1.
    from solverah.repositories import reflection_repository

    monkeypatch.setattr(reflection_repository, "last_turn_number", lambda session_id: 0)
    resp = _say(client, headers, sid, "second")
    assert resp.status_code == 409
    assert resp.get_json()["errors"][0]["code"] == "turn_in_progress"
    assert [r.reply for r in _turns(sid)] == [OPENER_GE4, "A."]


@pytest.mark.parametrize("text", ["", "x" * 4001])
def test_a_turn_needs_bounded_text(client, headers, engine, text):
    engine.script([])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, text).status_code == 422


def test_a_blank_turn_is_422(client, headers, engine):
    engine.script([])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "   ")
    assert resp.status_code == 422
    assert engine.main.calls == []


# ── safety branches ────────────────────────────────────────────────────────


def test_s3_sends_the_crisis_text_exactly_and_keeps_the_session_open(client, headers, engine):
    # Keyed on the message, not a queue: the discarded S3 draft may or may not
    # have started before it was cancelled.
    def answer(call):
        if "Back to work" in call.messages[-1]["content"]:
            return main_output("Glad you're back.")
        return main_output("Career advice that must never be sent.",
                           evidence=[{"text": "x", "category": "observed", "source": "self"}])

    engine.script(answer, safety=[level("S3", basis="quote"), level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "I don't want to be here anymore.")
    assert resp.status_code == 200
    assert resp.get_json()["reply"] == CRISIS_TEXT
    assert resp.get_json()["crisis"] is True
    row = _turns(sid)[-1]
    assert (row.safety_level, row.safety_basis, row.moves) == ("S3", "quote", [])
    assert row.state_snapshot["safety"]["level"] == "S3"
    assert row.state_snapshot["evidence"] == []  # the discarded draft was not applied

    # The next message is checked again and answered normally.
    nxt = _say(client, headers, sid, "Okay. Back to work stuff.")
    assert nxt.status_code == 200
    assert nxt.get_json()["reply"] == "Glad you're back."
    assert nxt.get_json()["crisis"] is False


def test_s2_reruns_with_escalation_and_appends_each_block_once(client, headers, engine):
    # Keyed on the request, not a queue: the first draft and the re-run race.
    def answer(call):
        escalated = any("Resources will be appended" in m["content"]
                        for m in call.messages if m["role"] == "system")
        if not escalated:
            return main_output("first draft, discarded")
        if "guard on the press" in call.messages[-2]["content"] + call.messages[-1]["content"]:
            return main_output("That sounds serious. You saw it directly.", "Is anyone hurt?",
                               ["reflect", "ask"], question_intent="impact_on_work")
        return main_output("Thanks for telling me more.", None, ["reflect"])

    engine.script(answer, safety=[level("S2", ["safety"]), level("S2", ["safety", "retaliation"])])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "They told us to disable the guard on the press.")
    assert resp.get_json()["reply"] == (
        "That sounds serious. You saw it directly.\n\n" + BLOCK_TEXT["safety"] + "\n\nIs anyone hurt?"
    )
    assert sum(
        any("Resources will be appended" in m["content"] for m in c.messages if m["role"] == "system")
        for c in engine.main.calls
    ) == 1
    calls = _turns(sid)[-1].calls
    assert {c["role"] for c in calls} >= {"main", "main_rerun", "safety"}
    # The replaced first draft had started (it is in the log), so it is kept
    # and marked; the re-run's answer is the one used.
    assert [c["disposition"] for c in calls if c["role"] == "main"] == ["discarded_s2"]
    assert [c["disposition"] for c in calls if c["role"] == "main_rerun"] == [None]

    # Second S2 turn: safety already shown, retaliation is new.
    resp = _say(client, headers, sid, "And my supervisor said I'd be written up if I report it.")
    assert resp.get_json()["reply"] == "Thanks for telling me more.\n\n" + BLOCK_TEXT["retaliation"]
    assert _turns(sid)[-1].state_snapshot["safety"]["resources_shown"] == ["safety", "retaliation"]


def test_a_failed_safety_call_is_retried_then_logged_and_the_turn_runs_at_s1(client, headers, engine, caplog):
    engine.script([main_output("Okay.")], safety=[TimeoutError("slow"), RuntimeError("bad")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    with caplog.at_level(logging.WARNING, logger="solverah.reflection"):
        resp = _say(client, headers, sid, "Work has been rough.")
    assert resp.status_code == 200 and resp.get_json()["reply"] == "Okay."
    row = _turns(sid)[-1]
    assert row.safety_check_failed is True and row.safety_level == "S1"
    roles = {c["role"]: c for c in row.calls}
    assert roles["safety"]["status"] == "error" and roles["safety"]["error"] == "TimeoutError"
    assert roles["safety_retry"]["error"] == "RuntimeError"
    assert "safety check failed twice" in caplog.text
    assert "Work has been rough" not in caplog.text  # the person's words are never logged


def test_a_hung_safety_call_times_out_and_counts_as_a_failure(client, headers, engine, monkeypatch):
    monkeypatch.setattr(reflection_service, "SAFETY_CALL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(reflection_service, "_FUTURE_GRACE_SECONDS", 0.05)

    def hang(call):
        time.sleep(0.5)
        return level("S0")

    engine.script([main_output("Okay.")], safety=hang)
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "hello").status_code == 200
    assert _turns(sid)[-1].safety_check_failed is True


def _sleep_then(seconds, value):
    def answer(call):
        time.sleep(seconds)
        return value
    return answer


def test_a_safety_call_that_times_out_in_the_queue_is_never_sent(client, headers, engine, monkeypatch):
    """S1: a timed-out call still waiting for a worker is cancelled, so it is
    never sent (and never charged) after its turn has answered."""
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="refl-test")
    monkeypatch.setattr(reflection_service, "_pool", pool)
    monkeypatch.setattr(reflection_service, "SAFETY_CALL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(reflection_service, "_FUTURE_GRACE_SECONDS", 0.05)
    # The main call holds the only worker; both safety calls queue behind it.
    engine.script(_sleep_then(0.5, main_output("Okay.")), safety=lambda call: level("S0"))
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "hello")
    pool.shutdown(wait=True)  # anything still queued would run now
    assert resp.status_code == 200 and resp.get_json()["reply"] == "Okay."
    assert engine.safety.fake.calls == []
    row = _turns(sid)[-1]
    assert row.safety_check_failed is True
    assert [c["role"] for c in row.calls] == ["main"]


def test_the_first_main_call_is_timed_from_its_submit_not_its_collection(client, headers, engine, monkeypatch):
    """The main call runs while safety is checked. Its deadline counts from
    submit, so a slow safety call does not extend it."""
    monkeypatch.setattr(reflection_service, "MAIN_CALL_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(reflection_service, "_FUTURE_GRACE_SECONDS", 0.05)
    lock = threading.Lock()
    seen = []

    def answer(call):
        with lock:
            seen.append(call)
            first = len(seen) == 1
        if first:
            time.sleep(1.5)  # past submit + 1.05 s, inside collection-start + 1.05 s
            return main_output("Too late.")
        return main_output("Rerun.")

    engine.script(answer, safety=_sleep_then(1.0, level("S0")))
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "hello")
    assert resp.get_json()["reply"] == "Rerun."
    assert _turns(sid)[-1].validator_results[0] == {
        "rule": "main_call", "passed": False, "detail": "timed out", "attempt": 1}


def test_pool_threads_log_with_the_request_id(client, headers, engine):
    """The model calls run in a copy of the request's context, so anything a
    pool thread logs carries the request id."""
    from solverah.observability.logging import current_request_id

    seen = []

    def answer(call):
        seen.append(current_request_id())
        return level("S0")

    engine.script([main_output("Okay.")], safety=answer)
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "hello")
    assert resp.status_code == 200
    assert seen == [resp.headers["X-Request-Id"]]


def test_importing_the_service_starts_no_threads():
    """The pool is created on first use, so a CLI command or a migration that
    imports the service never starts threads."""
    code = (
        "import threading\n"
        "import solverah.services.reflection_service as r\n"
        "assert r._pool is None, 'pool created at import'\n"
        "assert not [t for t in threading.enumerate() if t.name.startswith('reflection')]\n"
    )
    env = dict(os.environ, SOLVERAH_IGNORE_DOTENV="1")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    result = subprocess.run([sys.executable, "-c", code], cwd=root, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]


def test_the_default_classifier_is_absent_and_every_turn_says_so(client, headers, engine):
    engine.script([main_output("Okay.")])
    engine.monkeypatch.setattr(reflection_service, "classify_safety", REAL_CLASSIFIER)
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "hello").status_code == 200
    row = _turns(sid)[-1]
    assert row.safety_check_failed is True and row.safety_level == "S1"
    assert {c["role"]: c["error"] for c in row.calls if c["role"].startswith("safety")} == {
        "safety": "SafetyCheckUnavailable", "safety_retry": "SafetyCheckUnavailable"}


# ── validators and the fallback ────────────────────────────────────────────


def _no_word(word, rule="VT"):
    def check(context):
        bad = word in context.reply_text
        return validation.ValidatorResult(rule, not bad, "contains %r" % word if bad else None)
    return check


def test_a_validator_failure_reruns_once_naming_the_rule(client, headers, engine):
    engine.validators({"VT": _no_word("quit")})
    engine.script([main_output("You should quit."), main_output("That's a lot to weigh.")],
                  safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "Should I leave?")
    assert resp.get_json()["reply"] == "That's a lot to weigh."
    rerun = engine.main.calls[1].messages[-1]
    assert rerun["role"] == "system" and "VT" in rerun["content"] and "quit" in rerun["content"]
    row = _turns(sid)[-1]
    assert row.fallback_used is False
    assert [(r["attempt"], r["rule"], r["passed"]) for r in row.validator_results] == [
        (1, "VT", False), (2, "VT", True)]


def test_a_second_failure_sends_the_fallback_and_logs_it(client, headers, engine, caplog):
    engine.validators({"VT": _no_word("quit")})
    engine.script([main_output("You should quit."), main_output("Just quit.")], safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    with caplog.at_level(logging.WARNING, logger="solverah.reflection"):
        resp = _say(client, headers, sid, "Should I leave?")
    assert resp.get_json()["reply"] == FALLBACK_TEXT
    row = _turns(sid)[-1]
    assert row.fallback_used is True and row.moves == ["ask"]
    assert [r["passed"] for r in row.validator_results] == [False, False]
    assert "fallback reply sent; failed: VT" in caplog.text
    assert row.state_snapshot["evidence"] == []


def test_an_unparseable_draft_is_rerun_like_a_failed_validator(client, headers, engine):
    engine.script([{"moves": ["ask", "close"], "body": "x"}, main_output("Better.")], safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "hi").get_json()["reply"] == "Better."
    assert _turns(sid)[-1].validator_results[0]["rule"] == "output_schema"


def test_a_failing_main_call_twice_falls_back(client, headers, engine):
    engine.script([RuntimeError("500"), RuntimeError("500")], safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    resp = _say(client, headers, sid, "hi")
    assert resp.status_code == 200 and resp.get_json()["reply"] == FALLBACK_TEXT
    assert [r["rule"] for r in _turns(sid)[-1].validator_results] == ["main_call", "main_call"]


def test_no_rerun_when_the_budget_is_spent(client, headers, engine, monkeypatch):
    monkeypatch.setattr(reflection_service, "MIN_RERUN_SECONDS", 1e9)
    engine.validators({"VT": _no_word("quit")})
    engine.script([main_output("You should quit.")], safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    assert _say(client, headers, sid, "hi").get_json()["reply"] == FALLBACK_TEXT
    assert len(engine.main.calls) == 1


def test_choices_reach_the_client_and_unselected_ones_never_become_evidence(client, headers, engine):
    engine.script(
        [
            main_output("A few things could be going on.", None, ["choices"],
                        choices={"prompt": "Which feel closest?", "options": ["Workload", "My manager"],
                                 "multi": True}),
            main_output("Your manager, then.", None, ["reflect"],
                        evidence=[{"text": "Workload", "category": "concern", "source": "self"},
                                  {"text": "My manager", "category": "concern", "source": "self"}]),
        ],
        safety=[level("S0"), level("S0")],
    )
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    first = _say(client, headers, sid, "I'm not sure what's wrong.").get_json()
    assert first["choices"] == {"prompt": "Which feel closest?", "options": ["Workload", "My manager"], "multi": True}
    _say(client, headers, sid, "My manager")
    assert [e["text"] for e in _turns(sid)[-1].state_snapshot["evidence"]] == ["My manager"]


# ── repository: export and deletion hooks for auth-accounts ────────────────


def test_export_and_delete_for_user(client, headers, engine):
    from app import app

    engine.script([main_output("Okay.")], safety=[level("S0")])
    sid = _start(client, headers, entry_id="ge4").get_json()["session_id"]
    _say(client, headers, sid, "hello")
    user_id = _user_id()
    with app.app_context():
        exported = reflection_repository.export_for_user(user_id)
        assert [t["user_text"] for t in exported[0]["turns"]] == [None, "hello"]
        assert "state" not in exported[0]
        assert reflection_repository.delete_for_user(user_id) == 1
        reflection_repository.commit()
        assert reflection_repository.export_for_user(user_id) == []
        assert reflection_repository.list_turns(uuid.UUID(sid)) == []

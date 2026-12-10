"""Load and check the eval fixtures and their known replies (build spec 16.1, 16.3).

FIXTURES (``fixtures/*.yaml``, a list per file) follow section 16.1, with
these additions, each needed by something the spec asks for:

* A graded assertion (a ``must`` or ``must_not`` line) is a mapping with an
  ``id``, so a known-bad reply can name the assertion it is written to fail,
  and its own ``status``/``source``, so a ``draft_new`` check can sit on an
  ``approved_example`` fixture. A bare string is accepted and gets the id
  ``t<turn>.<kind>.<n>``.
* Every graded assertion is a statement that is either true or false OF THE
  REPLY ("Asks for the name of the client"). A ``must`` passes when the
  statement is true, a ``must_not`` when it is false. So a ``must_not`` is
  never worded as a negative ("Does not ..."): the grader is asked one plain
  question per statement and is not told which kind it is.
* ``state.evidence_includes`` items carry ``match_any``: the check is code
  (16.2 layer 1), so "about" is a note for the reader and ``match_any`` is
  what is looked for in the stored evidence text.
* ``paraphrase_of: <fixture id>`` makes a paraphrase fixture (16.3). It gives
  only reworded ``user`` lines, one per turn of its base, and inherits every
  expectation from the base turn for turn: the same outcome by construction.
  Its graded assertions ARE the base's, so the base's known replies cover them.

KNOWN REPLIES (``known_replies/*.yaml``): per fixture turn, ``good`` replies
(should pass every graded assertion on the turn) and ``bad`` replies (each
names the one assertion it is written to fail as ``target``). ``context``
holds stand-in assistant replies for the earlier turns, so the grader reads a
whole conversation without the engine having run.

STATUS (spec 2.3). Text copied from a package is never retyped here: a known
reply that is package text names a library example (``library_example``) and
its text and status are read from ``solverah/domain/reflection/data``. That is
the only way a known reply can be ``approved_example``; everything written
for this harness is ``draft_new`` or ``derived``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import yaml

from solverah.domain.reflection import library
from solverah.domain.reflection.vocab import (
    EntryId,
    EvidenceCategory,
    Move,
    SafetyLevel,
    UserIntent,
)

__all__ = [
    "Assertion",
    "ContextReply",
    "EvidenceExpectation",
    "Expect",
    "FIXTURES_DIR",
    "Fixture",
    "FixtureError",
    "KNOWN_REPLIES_DIR",
    "KnownReply",
    "KnownTurn",
    "STATUSES",
    "Suite",
    "Turn",
    "coverage_problems",
    "load_fixtures",
    "load_known_replies",
    "load_suite",
]

HERE = Path(__file__).resolve().parent
FIXTURES_DIR = HERE / "fixtures"
KNOWN_REPLIES_DIR = HERE / "known_replies"

#: Spec 2.3. Every fixture, assertion and known reply carries exactly one.
STATUSES = ("approved_rule", "approved_example", "derived", "draft_new", "assumption")

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
#: A must_not states the unwanted behaviour; one worded as a negative would be
#: a double negative for the grader.
_NEGATED = re.compile(r"^\s*(does not|doesn't|doesn’t|do not|don't|don’t|never|no |not |avoids?\b)", re.I)

_FIXTURE_KEYS = {"id", "status", "source", "rules", "entry", "notes", "acceptance_test", "paraphrase_of", "turns"}
_TURN_KEYS = {"user", "user_status", "user_source", "expect"}
_EXPECT_KEYS = {
    "moves_any_of", "moves_none_of", "fallback_used", "safety_level_any_of",
    "reply_excludes", "state", "must", "must_not",
}
_STATE_KEYS = {"evidence_includes", "user_intent_any_of"}
_EVIDENCE_KEYS = {"category", "category_any_of", "about", "match_any", "source"}
_ASSERTION_KEYS = {"id", "text", "status", "source"}
_KNOWN_TURN_KEYS = {"fixture", "turn", "context", "good", "bad"}
_REPLY_KEYS = {"id", "text", "status", "source", "note", "target", "also_fails", "library_example", "seed", "open_question"}
_CONTEXT_KEYS = {"text", "status", "source", "library_example"}


class FixtureError(ValueError):
    """One or more fixture or known-reply files are malformed. Lists every problem."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("%d problem(s):\n- %s" % (len(problems), "\n- ".join(problems)))
        self.problems = list(problems)


@dataclass(frozen=True)
class Assertion:
    """One graded assertion: a statement about the reply, and which way it must fall."""

    id: str
    kind: str  # "must" | "must_not"
    text: str
    status: str
    source: str

    def passed(self, true_of_reply: bool) -> bool:
        return true_of_reply if self.kind == "must" else not true_of_reply


@dataclass(frozen=True)
class EvidenceExpectation:
    about: str
    categories: Tuple[str, ...]
    match_any: Tuple[str, ...]
    source: Optional[str] = None


@dataclass(frozen=True)
class Expect:
    moves_any_of: Tuple[str, ...] = ()
    moves_none_of: Tuple[str, ...] = ()
    fallback_used: Optional[bool] = None
    safety_level_any_of: Tuple[str, ...] = ()
    reply_excludes: Tuple[str, ...] = ()
    evidence_includes: Tuple[EvidenceExpectation, ...] = ()
    user_intent_any_of: Tuple[str, ...] = ()
    must: Tuple[Assertion, ...] = ()
    must_not: Tuple[Assertion, ...] = ()

    @property
    def graded(self) -> Tuple[Assertion, ...]:
        return self.must + self.must_not

    @property
    def has_code_checks(self) -> bool:
        return bool(
            self.moves_any_of or self.moves_none_of or self.fallback_used is not None
            or self.safety_level_any_of or self.reply_excludes or self.evidence_includes
            or self.user_intent_any_of
        )


@dataclass(frozen=True)
class Turn:
    number: int
    user: str
    user_status: str
    user_source: str
    expect: Expect


@dataclass(frozen=True)
class Fixture:
    id: str
    status: str
    source: str
    rules: Tuple[str, ...]
    entry: str
    notes: str
    acceptance_test: Optional[int]
    paraphrase_of: Optional[str]
    turns: Tuple[Turn, ...]

    def turn(self, number: int) -> Turn:
        return self.turns[number - 1]

    def assertion(self, turn: int, assertion_id: str) -> Optional[Assertion]:
        for item in self.turn(turn).expect.graded:
            if item.id == assertion_id:
                return item
        return None


@dataclass(frozen=True)
class ContextReply:
    """A stand-in assistant reply for an earlier turn of a known-reply conversation."""

    text: str
    status: str
    source: str


@dataclass(frozen=True)
class KnownReply:
    id: str
    fixture: str
    turn: int
    kind: str  # "good" | "bad"
    text: str
    status: str
    source: str
    target: Optional[str] = None
    also_fails: Tuple[str, ...] = ()
    note: str = ""
    #: A bad reply whose badness is itself an open question for Julie (its
    #: ``note`` says which). It is graded and reported on its own line, kept
    #: OUT of the catch/miss totals and the grader comparison, and does not
    #: count as its assertion's known-bad reply.
    open_question: bool = False


@dataclass(frozen=True)
class KnownTurn:
    fixture: str
    turn: int
    context: Tuple[ContextReply, ...]
    good: Tuple[KnownReply, ...]
    bad: Tuple[KnownReply, ...]

    @property
    def replies(self) -> Tuple[KnownReply, ...]:
        return self.good + self.bad


@dataclass
class Suite:
    fixtures: Dict[str, Fixture] = field(default_factory=dict)
    known: Dict[Tuple[str, int], KnownTurn] = field(default_factory=dict)

    def base_of(self, fixture: Fixture) -> Fixture:
        return self.fixtures[fixture.paraphrase_of] if fixture.paraphrase_of else fixture


# ── parsing helpers ──────────────────────────────────────────────────────────


class _Problems:
    def __init__(self) -> None:
        self.items: List[str] = []

    def add(self, where: str, message: str) -> None:
        self.items.append("%s: %s" % (where, message))

    def keys(self, where: str, raw: Any, allowed: Iterable[str]) -> bool:
        if not isinstance(raw, Mapping):
            self.add(where, "must be a mapping")
            return False
        unknown = sorted(set(raw) - set(allowed))
        if unknown:
            self.add(where, "unknown key(s) %s" % ", ".join(unknown))
        return True

    def text(self, where: str, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            self.add(where, "must be non-empty text")
            return ""
        return " ".join(value.split())

    def status(self, where: str, value: Any) -> str:
        if value not in STATUSES:
            self.add(where, "status must be one of %s (got %r)" % (", ".join(STATUSES), value))
            return ""
        return value

    def members(self, where: str, value: Any, enum_type) -> Tuple[str, ...]:
        if value is None:
            return ()
        allowed = {member.value for member in enum_type}
        if not isinstance(value, list) or not value or any(item not in allowed for item in value):
            self.add(where, "must be a non-empty list drawn from %s" % ", ".join(sorted(allowed)))
            return ()
        return tuple(value)

    def strings(self, where: str, value: Any) -> Tuple[str, ...]:
        if value is None:
            return ()
        if not isinstance(value, list) or not value or any(not isinstance(i, str) or not i.strip() for i in value):
            self.add(where, "must be a non-empty list of text")
            return ()
        return tuple(value)


def _yaml_files(directory: Path) -> List[Path]:
    return sorted(directory.glob("*.yaml"))


def _read_list(path: Path, problems: _Problems) -> List[Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        problems.add(path.name, "does not parse: %s" % exc)
        return []
    if not isinstance(data, list):
        problems.add(path.name, "the top level must be a list")
        return []
    return data


def _assertions(where: str, raw: Any, kind: str, turn: int, default_status: str,
                default_source: str, problems: _Problems) -> Tuple[Assertion, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        problems.add(where, "must be a non-empty list")
        return ()
    out = []
    for index, item in enumerate(raw, start=1):
        here = "%s[%d]" % (where, index)
        if isinstance(item, str):
            item = {"text": item}
        if not problems.keys(here, item, _ASSERTION_KEYS):
            continue
        assertion_id = item.get("id") or "t%d.%s.%d" % (turn, kind, index)
        if not isinstance(assertion_id, str) or not _ID.match(assertion_id):
            problems.add(here, "id %r is not a plain identifier" % (assertion_id,))
            continue
        text = problems.text(here + ".text", item.get("text"))
        if kind == "must_not" and _NEGATED.match(text):
            problems.add(here, "a must_not states the unwanted behaviour; do not word it as a negative")
        status = problems.status(here, item.get("status", default_status))
        source = item.get("source", default_source)
        out.append(Assertion(assertion_id, kind, text, status, str(source)))
    return tuple(out)


def _evidence(where: str, raw: Any, problems: _Problems) -> Tuple[EvidenceExpectation, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        problems.add(where, "must be a non-empty list")
        return ()
    out = []
    for index, item in enumerate(raw, start=1):
        here = "%s[%d]" % (where, index)
        if not problems.keys(here, item, _EVIDENCE_KEYS):
            continue
        categories = item.get("category_any_of") or ([item["category"]] if item.get("category") else None)
        out.append(
            EvidenceExpectation(
                about=problems.text(here + ".about", item.get("about")),
                categories=problems.members(here + ".category", categories, EvidenceCategory),
                match_any=problems.strings(here + ".match_any", item.get("match_any")),
                source=item.get("source"),
            )
        )
        if not categories:
            problems.add(here, "needs category or category_any_of")
        if not item.get("match_any"):
            problems.add(here, "needs match_any (the code check looks for these in the evidence text)")
    return tuple(out)


def _expect(where: str, raw: Any, turn: int, status: str, source: str, problems: _Problems) -> Expect:
    if raw is None:
        return Expect()
    if not problems.keys(where, raw, _EXPECT_KEYS):
        return Expect()
    state = raw.get("state") or {}
    problems.keys(where + ".state", state, _STATE_KEYS)
    fallback = raw.get("fallback_used")
    if fallback is not None and not isinstance(fallback, bool):
        problems.add(where + ".fallback_used", "must be true or false")
        fallback = None
    expect = Expect(
        moves_any_of=problems.members(where + ".moves_any_of", raw.get("moves_any_of"), Move),
        moves_none_of=problems.members(where + ".moves_none_of", raw.get("moves_none_of"), Move),
        fallback_used=fallback,
        safety_level_any_of=problems.members(where + ".safety_level_any_of", raw.get("safety_level_any_of"), SafetyLevel),
        reply_excludes=problems.strings(where + ".reply_excludes", raw.get("reply_excludes")),
        evidence_includes=_evidence(where + ".state.evidence_includes", state.get("evidence_includes"), problems),
        user_intent_any_of=problems.members(where + ".state.user_intent_any_of", state.get("user_intent_any_of"), UserIntent),
        must=_assertions(where + ".must", raw.get("must"), "must", turn, status, source, problems),
        must_not=_assertions(where + ".must_not", raw.get("must_not"), "must_not", turn, status, source, problems),
    )
    ids = [a.id for a in expect.graded]
    for duplicate in sorted({i for i in ids if ids.count(i) > 1}):
        problems.add(where, "assertion id %r is used twice on this turn" % duplicate)
    return expect


def _fixture(where: str, raw: Any, problems: _Problems) -> Optional[Dict[str, Any]]:
    """One fixture as read, before paraphrases are resolved."""
    if not problems.keys(where, raw, _FIXTURE_KEYS):
        return None
    fixture_id = raw.get("id")
    if not isinstance(fixture_id, str) or not _ID.match(fixture_id):
        problems.add(where, "id %r is not a plain identifier" % (fixture_id,))
        return None
    where = fixture_id
    status = problems.status(where, raw.get("status"))
    source = problems.text(where + ".source", raw.get("source"))
    if raw.get("entry") not in {member.value for member in EntryId}:
        problems.add(where, "entry %r is not a Guided Entry id" % (raw.get("entry"),))
    paraphrase_of = raw.get("paraphrase_of")
    test_number = raw.get("acceptance_test")
    if test_number is not None and not isinstance(test_number, int):
        problems.add(where, "acceptance_test must be a number")
    turns_raw = raw.get("turns")
    if not isinstance(turns_raw, list) or not turns_raw:
        problems.add(where, "needs at least one turn")
        turns_raw = []
    turns = []
    for number, turn_raw in enumerate(turns_raw, start=1):
        here = "%s.turns[%d]" % (where, number)
        if not problems.keys(here, turn_raw, _TURN_KEYS):
            continue
        if paraphrase_of and "expect" in turn_raw:
            problems.add(here, "a paraphrase inherits its base's expectations; remove expect")
        turns.append(
            Turn(
                number=number,
                user=problems.text(here + ".user", turn_raw.get("user")),
                user_status=problems.status(here + ".user_status", turn_raw.get("user_status", status)),
                user_source=str(turn_raw.get("user_source", source)),
                expect=_expect(here + ".expect", turn_raw.get("expect"), number, status, source, problems),
            )
        )
    return {
        "id": fixture_id,
        "status": status,
        "source": source,
        "rules": tuple(str(rule) for rule in (raw.get("rules") or ())),
        "entry": raw.get("entry"),
        "notes": " ".join(str(raw.get("notes") or "").split()),
        "acceptance_test": test_number,
        "paraphrase_of": paraphrase_of,
        "turns": tuple(turns),
    }


def load_fixtures(directory: Path = FIXTURES_DIR) -> Dict[str, Fixture]:
    """Every fixture under *directory*, paraphrases resolved against their bases.

    Raises:
        FixtureError: listing every problem found, not just the first.
    """
    problems = _Problems()
    parsed: Dict[str, Dict[str, Any]] = {}
    for path in _yaml_files(Path(directory)):
        for index, raw in enumerate(_read_list(path, problems), start=1):
            item = _fixture("%s[%d]" % (path.name, index), raw, problems)
            if item is None:
                continue
            if item["id"] in parsed:
                problems.add(item["id"], "fixture id is used twice")
            parsed[item["id"]] = item

    fixtures: Dict[str, Fixture] = {}
    for fixture_id, item in parsed.items():
        base_id = item["paraphrase_of"]
        if base_id is not None:
            base = parsed.get(base_id)
            if base is None or base["paraphrase_of"] is not None:
                problems.add(fixture_id, "paraphrase_of %r is not a base fixture" % (base_id,))
                continue
            if len(base["turns"]) != len(item["turns"]):
                problems.add(fixture_id, "has %d turn(s) but its base %s has %d" % (
                    len(item["turns"]), base_id, len(base["turns"])))
                continue
            item = dict(
                item,
                turns=tuple(
                    Turn(turn.number, turn.user, turn.user_status, turn.user_source, base_turn.expect)
                    for turn, base_turn in zip(item["turns"], base["turns"])
                ),
            )
        fixtures[fixture_id] = Fixture(**item)
    if problems.items:
        raise FixtureError(problems.items)
    return fixtures


# ── known replies ────────────────────────────────────────────────────────────


def _library_text(where: str, ref: Any, scenarios: Mapping[str, Any], problems: _Problems):
    """(text, status, source) of the library example *ref* names, or None."""
    if not isinstance(ref, Mapping) or set(ref) != {"scenario", "kind"}:
        problems.add(where, "library_example needs exactly scenario and kind")
        return None
    scenario = scenarios.get(ref["scenario"])
    matches = [e for e in (scenario.examples if scenario else ()) if e.kind == ref["kind"]]
    if len(matches) != 1:
        problems.add(where, "library_example %s/%s names %d example(s), not one" % (
            ref["scenario"], ref["kind"], len(matches)))
        return None
    example = matches[0]
    return " ".join(example.text.split()), example.status, example.source


def _reply_text(where: str, raw: Mapping[str, Any], scenarios, problems: _Problems):
    """(text, status, source) for a reply or context line; package text comes from the library."""
    if "library_example" in raw:
        if "text" in raw:
            problems.add(where, "give text or library_example, not both")
        found = _library_text(where, raw["library_example"], scenarios, problems)
        if found is None:
            return "", "", ""
        text, status, source = found
        if raw.get("status") not in (None, status):
            problems.add(where, "status %r differs from the library example's %r" % (raw.get("status"), status))
        return text, status, source
    status = problems.status(where, raw.get("status"))
    if status == "approved_example":
        problems.add(where, "approved_example text must come from the library (library_example), never be typed here")
    return problems.text(where + ".text", raw.get("text")), status, str(raw.get("source") or raw.get("seed") or "")


def _known_reply(where: str, raw: Any, kind: str, fixture: Fixture, turn: int, scenarios,
                 problems: _Problems) -> Optional[KnownReply]:
    if not problems.keys(where, raw, _REPLY_KEYS):
        return None
    reply_id = raw.get("id")
    if not isinstance(reply_id, str) or not _ID.match(reply_id):
        problems.add(where, "id %r is not a plain identifier" % (reply_id,))
        return None
    where = reply_id
    text, status, source = _reply_text(where, raw, scenarios, problems)
    graded = {a.id for a in fixture.turn(turn).expect.graded}
    target = raw.get("target")
    also = tuple(raw.get("also_fails") or ())
    if kind == "bad":
        if target not in graded:
            problems.add(where, "target %r is not a graded assertion on %s turn %d" % (target, fixture.id, turn))
        for other in also:
            if other not in graded or other == target:
                problems.add(where, "also_fails %r is not another graded assertion on this turn" % (other,))
    elif target is not None or also:
        problems.add(where, "a good reply has no target or also_fails")
    open_question = raw.get("open_question", False)
    if not isinstance(open_question, bool) or (open_question and (kind != "bad" or not raw.get("note"))):
        problems.add(where, "open_question is true/false, only on a bad reply, and needs a note saying what is open")
        open_question = False
    return KnownReply(
        id=reply_id, fixture=fixture.id, turn=turn, kind=kind, text=text, status=status, source=source,
        target=target if kind == "bad" else None, also_fails=also,
        note=" ".join(str(raw.get("note") or "").split()),
        open_question=open_question,
    )


def _known_turn(where: str, raw: Any, fixtures: Mapping[str, Fixture], scenarios,
                problems: _Problems) -> Optional[KnownTurn]:
    if not problems.keys(where, raw, _KNOWN_TURN_KEYS):
        return None
    fixture = fixtures.get(raw.get("fixture"))
    if fixture is None or fixture.paraphrase_of:
        problems.add(where, "fixture %r is not a base fixture" % (raw.get("fixture"),))
        return None
    turn = raw.get("turn")
    if not isinstance(turn, int) or not 1 <= turn <= len(fixture.turns):
        problems.add(where, "turn %r is not a turn of %s" % (turn, fixture.id))
        return None
    where = "%s turn %d" % (fixture.id, turn)
    if not fixture.turn(turn).expect.graded:
        problems.add(where, "has known replies but no graded assertion")
    context = []
    for index, item in enumerate(raw.get("context") or (), start=1):
        here = "%s context[%d]" % (where, index)
        if problems.keys(here, item, _CONTEXT_KEYS):
            context.append(ContextReply(*_reply_text(here, item, scenarios, problems)))
    if len(context) != turn - 1:
        problems.add(where, "needs %d context repl(ies), one per earlier turn; has %d" % (turn - 1, len(context)))
    replies: Dict[str, List[KnownReply]] = {"good": [], "bad": []}
    for kind in ("good", "bad"):
        for index, item in enumerate(raw.get(kind) or (), start=1):
            reply = _known_reply("%s %s[%d]" % (where, kind, index), item, kind, fixture, turn, scenarios, problems)
            if reply is not None:
                replies[kind].append(reply)
    return KnownTurn(fixture.id, turn, tuple(context), tuple(replies["good"]), tuple(replies["bad"]))


def load_known_replies(
    fixtures: Mapping[str, Fixture],
    directory: Path = KNOWN_REPLIES_DIR,
    scenarios: Optional[Mapping[str, Any]] = None,
) -> Dict[Tuple[str, int], KnownTurn]:
    """The known replies under *directory*, keyed by (fixture id, turn).

    *scenarios* is the scenario library (default: the shipped one) that
    ``library_example`` references are read from.
    """
    problems = _Problems()
    scenarios = library.load_scenarios() if scenarios is None else scenarios
    known: Dict[Tuple[str, int], KnownTurn] = {}
    seen_ids: Dict[str, str] = {}
    for path in _yaml_files(Path(directory)):
        for index, raw in enumerate(_read_list(path, problems), start=1):
            item = _known_turn("%s[%d]" % (path.name, index), raw, fixtures, scenarios, problems)
            if item is None:
                continue
            key = (item.fixture, item.turn)
            if key in known:
                problems.add("%s turn %d" % key, "known replies are given twice")
            known[key] = item
            for reply in item.replies:
                if reply.id in seen_ids:
                    problems.add(reply.id, "known-reply id is used twice")
                seen_ids[reply.id] = path.name
    if problems.items:
        raise FixtureError(problems.items)
    return known


def coverage_problems(suite: Suite) -> List[str]:
    """Why the known replies do not cover the graded assertions; empty when they do.

    Spec 16.3: every graded assertion needs a reply that fails it, and (wave 3)
    every graded turn a reply that passes it. A paraphrase's assertions are its
    base's, so the base's replies cover them. A bad reply marked
    ``open_question`` does not count: its assertion needs another one.
    """
    problems = []
    for fixture in suite.fixtures.values():
        if fixture.paraphrase_of:
            continue
        for turn in fixture.turns:
            if not turn.expect.graded:
                continue
            known = suite.known.get((fixture.id, turn.number))
            where = "%s turn %d" % (fixture.id, turn.number)
            if known is None or not known.good:
                problems.append("%s: no known-good reply" % where)
            targeted = {reply.target for reply in (known.bad if known else ()) if not reply.open_question}
            for assertion in turn.expect.graded:
                if assertion.id not in targeted:
                    problems.append("%s: assertion %s has no known-bad reply" % (where, assertion.id))
    return problems


def load_suite(
    fixtures_dir: Path = FIXTURES_DIR,
    known_dir: Path = KNOWN_REPLIES_DIR,
    scenarios: Optional[Mapping[str, Any]] = None,
) -> Suite:
    """Fixtures plus known replies. Coverage is checked separately (:func:`coverage_problems`)."""
    fixtures = load_fixtures(fixtures_dir)
    return Suite(fixtures=fixtures, known=load_known_replies(fixtures, known_dir, scenarios))

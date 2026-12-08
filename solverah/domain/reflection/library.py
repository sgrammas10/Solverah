"""Loaders for the Reflection Engine's data files (spec sections 9-14, 21.4).

The files live in ``solverah/domain/reflection/data/`` and are written by hand
(content track, wave 1B). Every loader takes the directory, so a test can point
it at ``tmp_path`` and never depend on the shipped content.

Validation is strict on STRUCTURE -- required keys, closed vocabularies, every
record's ``status`` label (spec 2.3) -- because a malformed record that loads
silently is a rule the engine silently stops following. It does not judge
wording. Every failure is a :class:`ReflectionDataError` naming the file and
the record.

:func:`load_config` loads all seven files into one :class:`ReflectionConfig`.
:func:`cached_config` memoises ONE config (the shipped directory): the files
are fixed at deploy time, so an edit needs a restart, the same as code.
"""

from __future__ import annotations

import datetime
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import yaml

from .vocab import EntryId, ResourceBlock

__all__ = [
    "ACTIVITY_HELP_MODES",
    "Activity",
    "DATA_DIR",
    "INTERFACE_KINDS",
    "InterfaceItem",
    "MAX_RETRIEVED_SCENARIOS",
    "MustNotFamily",
    "QuestionIntent",
    "ReflectionConfig",
    "ReflectionDataError",
    "ResourceConfig",
    "ResourceText",
    "Scenario",
    "ScenarioExample",
    "SituationTag",
    "STATUS_LABELS",
    "allowed_activities",
    "cached_config",
    "entry_scenarios",
    "retrievable_examples",
    "retrieve_scenarios",
    "load_activities",
    "load_crisis_cues",
    "load_config",
    "load_interface_text",
    "load_must_not_phrases",
    "load_question_intents",
    "load_resources",
    "load_scenarios",
    "load_situation_tags",
]

DATA_DIR = Path(__file__).resolve().parent / "data"

#: Spec section 2.3. Every record carries exactly one.
STATUS_LABELS = frozenset(
    {"approved_rule", "approved_example", "derived", "draft_new", "assumption"}
)
INTERFACE_KINDS = frozenset({"prompt", "entry_label", "opener", "fallback", "preferred_wording"})
ACTIVITY_HELP_MODES = frozenset({"yes", "limited", "no"})
_ENTRY_IDS = frozenset(entry.value for entry in EntryId)

PathLike = Union[str, Path]


class ReflectionDataError(ValueError):
    """A data file is missing or does not match its documented format."""

    def __init__(self, filename: str, detail: str) -> None:
        super().__init__("%s: %s" % (filename, detail))
        self.filename = filename
        self.detail = detail


# ── record types ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class InterfaceItem:
    id: str
    kind: str
    entry: Optional[str]
    text: str
    status: str
    source: str


@dataclass(frozen=True)
class ScenarioExample:
    kind: str
    status: str
    source: str
    text: str
    #: False keeps the example out of what the main call is shown (spec 21.7:
    #: the E4-11 closing conflicts with C5). The text stays in the library.
    retrieve: bool = True
    retrieve_note: Optional[str] = None


@dataclass(frozen=True)
class Scenario:
    id: str
    entry: str
    parent: Optional[str]
    title: str
    situation_tag: Optional[str]
    key_distinction: str
    response_rule: Optional[str]
    practical_start: str
    practical_start_status: str
    do_not: Tuple[str, ...]
    notes: Tuple[str, ...]
    gaps: Tuple[str, ...]
    status: str
    source: str
    examples: Tuple[ScenarioExample, ...]


@dataclass(frozen=True)
class SituationTag:
    tag: str
    scenarios: Tuple[str, ...]
    shared_reasoning: str
    shared_start: str
    shared_must_not: Tuple[str, ...]
    status: str
    source: str


@dataclass(frozen=True)
class Activity:
    id: str
    name: str
    entries: Tuple[str, ...]
    trigger: str
    built: bool
    help_mode: str
    help_in_conversation: str
    status: str
    source: str


@dataclass(frozen=True)
class ResourceText:
    text: str
    status: str
    source: str
    verified_on: Optional[str]
    review: Optional[str]


@dataclass(frozen=True)
class ResourceConfig:
    blocks: Mapping[str, ResourceText]
    allowed_tokens: Tuple[str, ...]


@dataclass(frozen=True)
class MustNotFamily:
    id: str
    description: str
    patterns: Tuple[str, ...]


@dataclass(frozen=True)
class QuestionIntent:
    id: str
    asks_about: str
    may_repeat: bool
    status: str
    source: str


@dataclass(frozen=True)
class ReflectionConfig:
    interface_text: Mapping[str, InterfaceItem]
    scenarios: Mapping[str, Scenario]
    situation_tags: Mapping[str, SituationTag]
    activities: Mapping[str, Activity]
    resources: ResourceConfig
    must_not_phrases: Tuple[MustNotFamily, ...]
    question_intents: Mapping[str, QuestionIntent]

    def text(self, item_id: str) -> str:
        """The fixed interface text for *item_id*.

        Raises:
            KeyError: no such item.
        """
        return self.interface_text[item_id].text


# ── helpers ────────────────────────────────────────────────────────────────


class _Reader:
    """Field access for one file, raising :class:`ReflectionDataError` with context."""

    def __init__(self, filename: str) -> None:
        self.filename = filename

    def fail(self, where: str, detail: str) -> ReflectionDataError:
        return ReflectionDataError(self.filename, "%s: %s" % (where, detail))

    def mapping(self, value: Any, where: str) -> Mapping[str, Any]:
        if not isinstance(value, Mapping):
            raise self.fail(where, "expected a mapping")
        return value

    def records(self, document: Any, key: str) -> List[Mapping[str, Any]]:
        document = self.mapping(document, "top level")
        value = document.get(key)
        if not isinstance(value, list):
            raise self.fail("top level", "expected a list under %r" % key)
        return [self.mapping(item, "%s[%d]" % (key, index)) for index, item in enumerate(value)]

    def text(self, record: Mapping[str, Any], key: str, where: str, *, required: bool = True) -> Optional[str]:
        if key not in record:
            raise self.fail(where, "missing %r" % key)
        value = record[key]
        if value is None and not required:
            return None
        if not isinstance(value, str) or (required and not value.strip()):
            raise self.fail(where, "%r must be a non-empty string" % key)
        return value.strip()

    def optional_text(self, record: Mapping[str, Any], key: str, where: str) -> Optional[str]:
        """A string, null, or absent."""
        value = record.get(key)
        if value is None:
            return None
        # YAML reads an unquoted 2026-12-07 as a date; keep it as ISO text.
        if isinstance(value, datetime.date):
            return value.isoformat()
        if not isinstance(value, str):
            raise self.fail(where, "%r must be a string or null" % key)
        return value.strip() or None

    def strings(self, record: Mapping[str, Any], key: str, where: str) -> Tuple[str, ...]:
        if key not in record:
            raise self.fail(where, "missing %r" % key)
        value = record[key]
        if value is None:
            return ()
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise self.fail(where, "%r must be a list of strings" % key)
        return tuple(v.strip() for v in value)

    def boolean(self, record: Mapping[str, Any], key: str, where: str) -> bool:
        value = record.get(key)
        if not isinstance(value, bool):
            raise self.fail(where, "%r must be true or false" % key)
        return value

    def status(self, record: Mapping[str, Any], where: str, key: str = "status") -> str:
        value = self.text(record, key, where)
        if value not in STATUS_LABELS:
            raise self.fail(where, "%r %r is not a status label (spec 2.3)" % (key, value))
        return value

    def entry(self, value: Any, where: str, *, nullable: bool) -> Optional[str]:
        if value is None and nullable:
            return None
        if value not in _ENTRY_IDS:
            raise self.fail(where, "unknown entry %r" % (value,))
        return value

    def unique(self, ids: Sequence[str]) -> None:
        seen = set()
        for item_id in ids:
            if item_id in seen:
                raise self.fail(item_id, "duplicate id")
            seen.add(item_id)


def _read_yaml(data_dir: PathLike, filename: str) -> Any:
    path = Path(data_dir) / filename
    try:
        with open(path, encoding="utf-8") as handle:
            return yaml.safe_load(handle)
    except FileNotFoundError as exc:
        raise ReflectionDataError(filename, "file not found in %s" % Path(data_dir)) from exc
    except yaml.YAMLError as exc:
        raise ReflectionDataError(filename, "not valid YAML: %s" % exc) from exc


# ── loaders ────────────────────────────────────────────────────────────────


def load_interface_text(data_dir: PathLike = DATA_DIR) -> Dict[str, InterfaceItem]:
    """``interface_text.yaml``: fixed strings by id (spec 9.1, 9.3, 14)."""
    r = _Reader("interface_text.yaml")
    items: Dict[str, InterfaceItem] = {}
    for index, record in enumerate(r.records(_read_yaml(data_dir, r.filename), "items")):
        where = "items[%d]" % index
        item_id = r.text(record, "id", where)
        kind = r.text(record, "kind", where)
        if kind not in INTERFACE_KINDS:
            raise r.fail(where, "unknown kind %r" % kind)
        if item_id in items:
            raise r.fail(where, "duplicate id %r" % item_id)
        items[item_id] = InterfaceItem(
            id=item_id,
            kind=kind,
            entry=r.entry(record.get("entry"), where, nullable=True),
            text=r.text(record, "text", where),
            status=r.status(record, where),
            source=r.text(record, "source", where),
        )
    return items


def load_scenarios(data_dir: PathLike = DATA_DIR) -> Dict[str, Scenario]:
    """``scenarios.yaml``: the scenario library (spec 10)."""
    r = _Reader("scenarios.yaml")
    scenarios: Dict[str, Scenario] = {}
    for index, record in enumerate(r.records(_read_yaml(data_dir, r.filename), "scenarios")):
        where = "scenarios[%d]" % index
        scenario_id = r.text(record, "id", where)
        where = "scenario %s" % scenario_id
        if scenario_id in scenarios:
            raise r.fail(where, "duplicate id")
        examples = []
        for ex_index, example in enumerate(record.get("examples") or []):
            ex_where = "%s examples[%d]" % (where, ex_index)
            example = r.mapping(example, ex_where)
            retrieve = example.get("retrieve", True)
            if not isinstance(retrieve, bool):
                raise r.fail(ex_where, "'retrieve' must be true or false")
            retrieve_note = r.optional_text(example, "retrieve_note", ex_where)
            if not retrieve and retrieve_note is None:
                raise r.fail(ex_where, "'retrieve: false' needs a 'retrieve_note' saying why")
            examples.append(
                ScenarioExample(
                    kind=r.text(example, "kind", ex_where),
                    status=r.status(example, ex_where),
                    source=r.text(example, "source", ex_where),
                    text=r.text(example, "text", ex_where),
                    retrieve=retrieve,
                    retrieve_note=retrieve_note,
                )
            )
        scenarios[scenario_id] = Scenario(
            id=scenario_id,
            entry=r.entry(record.get("entry"), where, nullable=False),
            parent=r.optional_text(record, "parent", where),
            title=r.text(record, "title", where),
            situation_tag=r.optional_text(record, "situation_tag", where),
            key_distinction=r.text(record, "key_distinction", where),
            response_rule=r.optional_text(record, "response_rule", where),
            practical_start=r.text(record, "practical_start", where),
            practical_start_status=r.status(record, where, key="practical_start_status"),
            do_not=r.strings(record, "do_not", where),
            notes=r.strings(record, "notes", where),
            gaps=r.strings(record, "gaps", where),
            status=r.status(record, where),
            source=r.text(record, "source", where),
            examples=tuple(examples),
        )
    for scenario in scenarios.values():
        if scenario.parent is not None and scenario.parent not in scenarios:
            raise r.fail("scenario %s" % scenario.id, "parent %r is not a scenario" % scenario.parent)
    return scenarios


def load_situation_tags(data_dir: PathLike = DATA_DIR) -> Dict[str, SituationTag]:
    """``situation_tags.yaml``: overlapping situations (spec 11)."""
    r = _Reader("situation_tags.yaml")
    tags: Dict[str, SituationTag] = {}
    for index, record in enumerate(r.records(_read_yaml(data_dir, r.filename), "tags")):
        where = "tags[%d]" % index
        tag = r.text(record, "tag", where)
        if tag in tags:
            raise r.fail(where, "duplicate tag %r" % tag)
        tags[tag] = SituationTag(
            tag=tag,
            scenarios=r.strings(record, "scenarios", where),
            shared_reasoning=r.text(record, "shared_reasoning", where),
            shared_start=r.text(record, "shared_start", where),
            shared_must_not=r.strings(record, "shared_must_not", where),
            status=r.status(record, where),
            source=r.text(record, "source", where),
        )
    return tags


def load_activities(data_dir: PathLike = DATA_DIR) -> Dict[str, Activity]:
    """``activities.yaml``: the optional-activity registry (spec 12)."""
    r = _Reader("activities.yaml")
    activities: Dict[str, Activity] = {}
    for index, record in enumerate(r.records(_read_yaml(data_dir, r.filename), "activities")):
        where = "activities[%d]" % index
        activity_id = r.text(record, "id", where)
        if activity_id in activities:
            raise r.fail(where, "duplicate id %r" % activity_id)
        entries = r.strings(record, "entries", where)
        for entry in entries:
            r.entry(entry, where, nullable=False)
        # YAML 1.1 (PyYAML) reads an unquoted `yes` / `no` as a boolean.
        raw_mode = record.get("help_mode")
        if isinstance(raw_mode, bool):
            record = dict(record, help_mode="yes" if raw_mode else "no")
        help_mode = r.text(record, "help_mode", where)
        if help_mode not in ACTIVITY_HELP_MODES:
            raise r.fail(where, "help_mode %r is not yes, limited or no" % help_mode)
        activities[activity_id] = Activity(
            id=activity_id,
            name=r.text(record, "name", where),
            entries=entries,
            trigger=r.text(record, "trigger", where),
            built=r.boolean(record, "built", where),
            help_mode=help_mode,
            help_in_conversation=r.text(record, "help_in_conversation", where),
            status=r.status(record, where),
            source=r.text(record, "source", where),
        )
    return activities


def load_resources(data_dir: PathLike = DATA_DIR) -> ResourceConfig:
    """``resources.yaml``: reviewed safety text (spec 13.4). All five blocks required."""
    r = _Reader("resources.yaml")
    document = r.mapping(_read_yaml(data_dir, r.filename), "top level")
    raw_blocks = r.mapping(document.get("blocks"), "blocks")
    expected = {block.value for block in ResourceBlock}
    unknown = set(raw_blocks) - expected
    missing = expected - set(raw_blocks)
    if unknown:
        raise r.fail("blocks", "unknown block(s) %s" % sorted(unknown))
    if missing:
        raise r.fail("blocks", "missing block(s) %s" % sorted(missing))
    blocks = {}
    for name in sorted(expected):
        where = "blocks.%s" % name
        record = r.mapping(raw_blocks[name], where)
        blocks[name] = ResourceText(
            text=" ".join(r.text(record, "text", where).split()),
            status=r.status(record, where),
            source=r.text(record, "source", where),
            verified_on=r.optional_text(record, "verified_on", where),
            review=r.optional_text(record, "review", where),
        )
    return ResourceConfig(
        blocks=blocks,
        allowed_tokens=r.strings(document, "allowed_tokens", "top level"),
    )


def load_must_not_phrases(data_dir: PathLike = DATA_DIR) -> Tuple[MustNotFamily, ...]:
    """``must_not_phrases.yaml``: V5's pattern families (spec 14.1)."""
    r = _Reader("must_not_phrases.yaml")
    families = []
    for index, record in enumerate(r.records(_read_yaml(data_dir, r.filename), "families")):
        where = "families[%d]" % index
        patterns = r.strings(record, "patterns", where)
        if not patterns or not all(patterns):
            raise r.fail(where, "patterns must be a non-empty list of non-empty strings")
        if "status" in record:
            r.status(record, where)
        families.append(
            MustNotFamily(
                id=r.text(record, "id", where),
                description=r.text(record, "description", where),
                patterns=patterns,
            )
        )
    r.unique([family.id for family in families])
    return tuple(families)


def load_question_intents(data_dir: PathLike = DATA_DIR) -> Dict[str, QuestionIntent]:
    """``question_intents.yaml``: the closed ``question_intent`` list (Appendix C)."""
    r = _Reader("question_intents.yaml")
    intents: Dict[str, QuestionIntent] = {}
    for index, record in enumerate(r.records(_read_yaml(data_dir, r.filename), "intents")):
        where = "intents[%d]" % index
        intent_id = r.text(record, "id", where)
        if intent_id in intents:
            raise r.fail(where, "duplicate id %r" % intent_id)
        intents[intent_id] = QuestionIntent(
            id=intent_id,
            asks_about=r.text(record, "asks_about", where),
            may_repeat=r.boolean(record, "may_repeat", where),
            status=r.status(record, where),
            source=r.text(record, "source", where),
        )
    return intents


def load_config(data_dir: PathLike = DATA_DIR) -> ReflectionConfig:
    """Load and validate all seven files.

    Raises:
        ReflectionDataError: the first file that is missing or malformed.
    """
    return ReflectionConfig(
        interface_text=load_interface_text(data_dir),
        scenarios=load_scenarios(data_dir),
        situation_tags=load_situation_tags(data_dir),
        activities=load_activities(data_dir),
        resources=load_resources(data_dir),
        must_not_phrases=load_must_not_phrases(data_dir),
        question_intents=load_question_intents(data_dir),
    )


@lru_cache(maxsize=1)
def _cached(data_dir: str) -> ReflectionConfig:
    return load_config(data_dir)


def cached_config(data_dir: PathLike = DATA_DIR) -> ReflectionConfig:
    """:func:`load_config`, memoised for ONE directory (bounded: ``maxsize=1``)."""
    return _cached(str(Path(data_dir).resolve()))


# ── retrieval (spec 7.1, 10.1) ─────────────────────────────────────────────

#: Spec 10.1: at most three scenario records per main call.
MAX_RETRIEVED_SCENARIOS = 3

#: Words too common in workplace talk to tell one scenario from another. The
#: fallback below weights words by rarity anyway; this list only removes noise.
_STOPWORDS = frozenset(
    """
    about after again also always because been before being but cannot could
    does doing don't down even every from going have having here into just
    know like make more most much never only other over really said same
    should some still such than that their them then there these they thing
    things think this those through time very want what when where which
    while will with work would your you're
    """.split()
)
_WORD = re.compile(r"[a-z][a-z']+")
#: Words shorter than this are ignored; longer ones are cut to this many
#: letters, a crude stem ("excluded"/"exclusion", "manager"/"management").
_STEM = 5


def _stems(text: str) -> set:
    out = set()
    for word in _WORD.findall(text.lower()):
        word = word.strip("'")
        if len(word) < 4 or word in _STOPWORDS:
            continue
        out.add(word[:_STEM])
    return out


def entry_scenarios(config: ReflectionConfig, entry_id: Optional[str]) -> List[Scenario]:
    """The scenarios a conversation from *entry_id* draws on, in library order.

    A labelled entry draws on its own records. ``other`` (or no entry) draws on
    the whole library: the person could be anywhere (spec 9.5).
    """
    scenarios = list(config.scenarios.values())
    if entry_id in (None, EntryId.OTHER.value):
        return scenarios
    return [scenario for scenario in scenarios if scenario.entry == entry_id]


def retrievable_examples(scenario: Scenario) -> Tuple[ScenarioExample, ...]:
    """The examples the main call may be shown (``retrieve: false`` ones left out)."""
    return tuple(example for example in scenario.examples if example.retrieve)


def _keyword_match(candidates: Sequence[Scenario], query_text: str) -> List[Scenario]:
    """Rank *candidates* by the rare words they share with *query_text*.

    Each scenario's vocabulary is its title, key distinction, situation tag and
    notes (the notes carry the package's sample opening statement). A shared
    stem scores ``log(N / df)``, so a word every scenario uses ("manager")
    counts for nothing and a distinctive one ("credit", "excluded") counts most.
    Only scenarios that score above zero are returned; ties keep library order.
    """
    query = _stems(query_text)
    if not query or not candidates:
        return []
    vocab = [
        _stems(" ".join([s.title, s.key_distinction, (s.situation_tag or "").replace("_", " ")] + list(s.notes)))
        for s in candidates
    ]
    total = len(candidates)
    frequency: Dict[str, int] = {}
    for stems in vocab:
        for stem in stems:
            frequency[stem] = frequency.get(stem, 0) + 1
    scored = []
    for index, (scenario, stems) in enumerate(zip(candidates, vocab)):
        score = sum(math.log(total / frequency[stem]) for stem in query & stems)
        if score > 0:
            scored.append((-score, index, scenario))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [scenario for _score, _index, scenario in scored]


def retrieve_scenarios(
    config: ReflectionConfig,
    state: Mapping[str, Any],
    query_text: str = "",
    *,
    limit: int = MAX_RETRIEVED_SCENARIOS,
) -> List[Scenario]:
    """The scenario records for this main call (spec 10.1), at most *limit*.

    1. The top hypotheses in ``state["scenario_hypotheses"]`` (the state keeps
       them sorted by weight), skipping ids the library does not have.
    2. With no usable hypothesis yet, a keyword fallback over the entry's
       records (:func:`_keyword_match` on *query_text*: the person's words so
       far). No match returns no records rather than arbitrary ones.
    """
    chosen: List[Scenario] = []
    for hypothesis in state.get("scenario_hypotheses") or []:
        scenario_id = hypothesis.get("scenario_id") if isinstance(hypothesis, Mapping) else None
        scenario = config.scenarios.get(scenario_id) if isinstance(scenario_id, str) else None
        if scenario is not None and scenario not in chosen:
            chosen.append(scenario)
        if len(chosen) >= limit:
            return chosen
    if chosen:
        return chosen
    return _keyword_match(entry_scenarios(config, state.get("entry_id")), query_text)[:limit]


def allowed_activities(config: ReflectionConfig, entry_id: Optional[str]) -> List[Activity]:
    """The activity rows listed for *entry_id* (spec 12.1). None for ``other``."""
    return [activity for activity in config.activities.values() if entry_id in activity.entries]


def load_crisis_cues(data_dir: PathLike = DATA_DIR) -> Tuple[str, ...]:
    """``crisis_cues.yaml``: the explicit self-harm phrases for V7 (spec 14)."""
    r = _Reader("crisis_cues.yaml")
    document = r.mapping(_read_yaml(data_dir, r.filename), "top level")
    cues = r.strings(document, "cues", "top level")
    if not cues or not all(cues):
        raise r.fail("top level", "cues must be a non-empty list of non-empty strings")
    r.status(document, "top level")
    return cues

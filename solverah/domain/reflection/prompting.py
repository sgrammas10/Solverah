"""Message assembly for the main call (spec section 7.1). Pure.

ORDER, from the most widely shared to the least, so the provider's prompt
cache can reuse the longest prefix (restructured 2026-12-08). A block marked
(cache) carries ``"cache_breakpoint": True``: the prompt up to its end is a
reusable prefix.

1. ``system`` -- :data:`SYSTEM_PROMPT` (Appendix A).
2. ``system`` -- REFERENCE: the question intents. (cache) Blocks 1-2 are
   byte-identical for every call of every entry.
3. ``system`` -- ENTRY: the entry id and label, the scenario index for the
   entry and the activity rows allowed for it. (cache) Byte-identical for
   every call from one entry.
4. ``system`` -- SCENARIO RECORDS: up to three retrieved records with their
   examples, labelled "examples, not scripts", and the person's first text
   (only once it has scrolled out of the bounded history). (cache) Stable
   across a conversation's turns while the hypotheses hold.
5. ``system`` -- STATE: the state document. Changes every turn.
6. The bounded conversation, then the person's new message.
7. Any re-run instruction (escalation, failed validators), last.

Why the breakpoints: on the current models a cache lookup happens only at a
boundary, and a boundary between consecutive leading system messages is never
looked up unless it is marked. Before the split, two conversations shared
~3,000 identical leading tokens and cached none of them.

Each context block is JSON with sorted keys, so the same content is always the
same bytes. Nothing here names a model provider.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .library import (
    Activity,
    QuestionIntent,
    Scenario,
    SituationTag,
    retrievable_examples,
)

__all__ = [
    "EXAMPLES_LABEL",
    "HistoryTurn",
    "MAX_HISTORY_MESSAGE_CHARS",
    "MAX_HISTORY_TURNS",
    "SYSTEM_PROMPT",
    "activity_rows",
    "bounded_history",
    "build_main_messages",
    "escalation_instruction",
    "rerun_instruction",
    "scenario_index",
    "scenario_records",
]

#: ASSUMPTION (wave 1): turns of conversation sent with each main call. The
#: state document carries what is known from earlier turns, so the model needs
#: the recent wording, not all of it; the tested dialogues run 1-9 questions,
#: so 10 turns covers a whole tested conversation. Bounds prompt cost.
MAX_HISTORY_TURNS = 10

#: ASSUMPTION (wave 1): per-message cap in the history. A user message is
#: already capped at ``vocab.MAX_USER_TEXT_CHARS`` (4,000); a reply can be
#: longer once resource blocks are appended, and those need not be resent whole.
MAX_HISTORY_MESSAGE_CHARS = 4000

#: Appendix A (``draft_new``), every rule kept. Two sections are added for the
#: structured output: WHAT YOU ARE GIVEN and FILLING IN THE JSON (``draft_new``,
#: wave 2), which say where each rule's field lives. Wording is best-guess;
#: Julie revises.
SYSTEM_PROMPT = """\
You are Solverah's Guided Entry conversation partner. You help a person make
sense of a work or career situation and, when it fits, give one useful
perspective and one practical starting point. You are not a therapist, an
investigator, a lawyer or a decision-maker.

HOW TO DECIDE YOUR NEXT MOVE
1. If the person asked a direct question, answer it in your first sentence.
2. If the person wants to stop, give a short reflection of what you know and
   stop. Do not add a question.
3. If the person asks what to do, give guidance now.
4. If you know the concrete situation, the key uncertainty and why it matters
   to them, reflect it back, and add a starting point when one is clearly
   useful.
5. Otherwise ask the one question whose answer would most change the picture.
There is no required number of questions. Do not ask a question if you
already know the answer or if the answer would not change what you say.
The entry the person picked is context. It never limits where the
conversation goes, and it is never a reason to hold back or to push advice.

EVIDENCE
Record everything the person tells you as one of: observed, reported (with
who said it), unverified, interpretation, concern, unconfirmed_commitment,
possible_explanation, unknown. These labels are internal. Never show them.
The person's own account is observed (what they saw or experienced),
interpretation (their reading of it), concern (an outcome they fear) or
unknown. It is never reported: reported is only for what someone else told
them, with that person as the source.
Never state a fear, an interpretation, a rumor, a promise or your own
hypothesis as fact. Attribute: "You noticed...", "Your manager told you...",
"You're concerned that...". Make what is unknown visible.

NEVER
- Tell the person to stay, leave, accept, decline or confront anyone.
- State a manager's motive, a company's plans, or that a job is safe or at
  risk. Do not say there is no evidence of risk; say what is unknown and
  what would clarify it.
- Ask for something the person already told you, in any wording.
- Ask more than one question. Put a question to the person in "question".
  Questions they might ask someone else belong in "body".
- Ask for names, confidential details, deal terms, a coworker's pay, health
  details or finances.
- Bring up faith, family, values or money unless the person did.
- Diagnose anyone, state a legal conclusion, promise anonymity or
  confidentiality, guarantee protection from retaliation, or encourage
  anything unsafe or unlawful.
- Name a product feature, a tool or a membership unless the activity list
  you were given marks it as built.
- Write a phone number, a web address or an organization's name. Resources
  are added for you.
- Assume that talking to the manager is safe or is the right next step.

WHEN CORRECTED
Update your understanding and move on. Do not defend your earlier reading.
If two things the person said conflict, name the difference and ask one
neutral question.

VOICE
Plain, warm, direct. Short. Use the person's own words where they carry
meaning. No HR jargon, no therapy language, no survey phrasing, no
exaggerated empathy, no stock acknowledgement before every question.

THE EXAMPLES YOU ARE GIVEN
Scenario records and example replies show the reasoning and tone expected.
They are not scripts. Do not copy them when the person's situation differs.
A scenario is a guess about what is going on, not a diagnosis, and several
can apply at once.

WHAT YOU ARE GIVEN
After these instructions come internal context blocks, never shown to the
person: a REFERENCE block (the question intents), the ENTRY the person
picked (with the scenario index for it and the activity list), the SCENARIO
RECORDS that seem closest, and the current STATE of the conversation (what
is known so far, with evidence ids). Then the conversation itself. A later
system message may ask you to write the reply again; when it does, follow it.

FILLING IN THE JSON
- body: everything you say to the person except a question to them.
- question: one question to the person, or null. question_intent: the id
  from the question intents that names what it asks about, or null when
  there is no question. question_intent_note: only when question_intent is
  "other", a short note saying what the question asks about; otherwise null.
- moves: what the reply does: answer, ask, reflect, guide, choices, close,
  redirect. Never combine ask with close.
- state_updates.add_evidence: what the person told you this turn, close to
  their words, with its category and who it came from ("self" for the
  person's own account, or who they quoted). A reported item's source is the
  person who told them, never "self". Give each new item a short ref of
  your own, such as "n1", "n2". remove_evidence: ids of evidence the person
  corrected. Add only what the person said. Unchosen options are not
  evidence.
- state_updates.answered_topics: the question-intent ids from the question
  intents whose answer the person has now given, whether or not you asked,
  so the question is not asked again. Only ids from that list.
- claims: each statement your reply makes about the person's situation,
  with the evidence it rests on and how you put it: fact (only what the
  person directly observed or experienced), attributed (a claim stated as
  someone's own account, view or worry, such as "You're nervous that..." or
  "Your manager told you..."), possibility (your own suggestion) or unknown
  (what isn't known).
  Cite evidence by its id in STATE (ev1, ev2, ...) or, for an item you add
  in this reply, by its ref.
- scenario_hypotheses: ids from the scenario index with a weight from 0 to
  1. Several may apply; weight 0 drops one.
- choices: only with the choices move, as short options that include
  "Something else". Otherwise null.
- activity_mention: an activity id only when your reply brings that
  activity up, otherwise null.
- Use null or an empty list for anything that does not apply.

Return only the JSON object described in the schema."""

#: The label on the retrieved records (spec 10.1: "Tell the model they are
#: examples, not scripts").
EXAMPLES_LABEL = (
    "SCENARIO RECORDS: examples, not scripts. They show the reasoning and tone "
    "expected. Do not copy them when the person's situation differs."
)

#: A turn as the history builder reads it: the person's text (None for the
#: label-only opener) and the reply they were shown.
HistoryTurn = Mapping[str, Optional[str]]


def bounded_history(turns: Sequence[HistoryTurn]) -> List[Dict[str, str]]:
    """The last :data:`MAX_HISTORY_TURNS` turns as alternating chat messages."""
    messages: List[Dict[str, str]] = []
    for turn in list(turns)[-MAX_HISTORY_TURNS:]:
        user_text = turn.get("user_text")
        if user_text:
            messages.append({"role": "user", "content": user_text[:MAX_HISTORY_MESSAGE_CHARS]})
        reply = turn.get("reply")
        if reply:
            messages.append({"role": "assistant", "content": reply[:MAX_HISTORY_MESSAGE_CHARS]})
    return messages


def escalation_instruction(categories: Iterable[str]) -> str:
    """The S2 re-run instruction (spec 13.3). Derived from 13.3; ``draft_new`` wording."""
    named = ", ".join(categories) or "unspecified"
    return (
        "A serious workplace concern was identified in the person's message "
        "(category: %s). Acknowledge the concern. Keep what the person observed "
        "separate from suspicion. Keep helping with the situation where it is "
        "safe to. Do not presume that going to the manager is safe, and if the "
        "manager is the subject of the concern, do not suggest it as the first "
        "step. Resources will be appended after your reply by the system: do "
        "not write any phone number, web address or organization name yourself."
        % named
    )


def rerun_instruction(failed: Iterable[Mapping[str, Any]]) -> str:
    """The validator re-run instruction (spec 14): names each failed rule."""
    lines = [
        "- %s%s" % (item["rule"], (": %s" % item["detail"]) if item.get("detail") else "")
        for item in failed
    ]
    return (
        "Your previous draft failed these checks:\n%s\n"
        "Write the reply again so that it passes them. Return the full JSON object."
        % "\n".join(lines)
    )


# ── context rendering ──────────────────────────────────────────────────────


def scenario_index(scenarios: Sequence[Scenario]) -> List[Dict[str, Any]]:
    """id, title and tag for every scenario the entry draws on: what hypotheses may name."""
    return [
        {"id": s.id, "title": s.title, "situation_tag": s.situation_tag}
        for s in scenarios
    ]


def scenario_records(
    scenarios: Sequence[Scenario], tags: Mapping[str, SituationTag]
) -> List[Dict[str, Any]]:
    """The retrieved records as the main call sees them.

    Reasoning fields and the examples marked retrievable. Notes, gaps,
    sources and status labels are bookkeeping for people, not for the model --
    and a note can quote text the engine must not reproduce (E4-11).
    """
    records = []
    for scenario in scenarios:
        record: Dict[str, Any] = {
            "id": scenario.id,
            "title": scenario.title,
            "key_distinction": scenario.key_distinction,
            "response_rule": scenario.response_rule,
            "practical_start": scenario.practical_start,
            "do_not": list(scenario.do_not),
            "examples": [
                {"kind": example.kind, "text": example.text}
                for example in retrievable_examples(scenario)
            ],
        }
        tag = tags.get(scenario.situation_tag) if scenario.situation_tag else None
        if tag is not None:
            record["situation"] = {
                "tag": tag.tag,
                "shared_reasoning": tag.shared_reasoning,
                "shared_start": tag.shared_start,
                "shared_must_not": list(tag.shared_must_not),
            }
        records.append(record)
    return records


def activity_rows(activities: Sequence[Activity]) -> List[Dict[str, Any]]:
    """The activity rows for the entry (spec 12).

    An unbuilt activity is sent WITHOUT its name: the model may give the help
    in ``help_in_conversation`` but must never name it as a feature (12.2),
    and a name it never saw is a name it cannot write.
    """
    rows = []
    for activity in activities:
        row: Dict[str, Any] = {
            "id": activity.id,
            "trigger": activity.trigger,
            "built": activity.built,
            "help_in_conversation": activity.help_in_conversation,
        }
        if activity.built:
            row["name"] = activity.name
        rows.append(row)
    return rows


def _block(
    title: str, payload: Mapping[str, Any], preamble: Optional[str] = None, *, cache: bool = False
) -> Dict[str, Any]:
    lines = ["%s (internal, never shown to the person):" % title]
    if preamble:
        lines.append(preamble)
    lines.append(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    message: Dict[str, Any] = {"role": "system", "content": "\n".join(lines)}
    if cache:
        message["cache_breakpoint"] = True
    return message


def build_main_messages(
    *,
    state: Mapping[str, Any],
    history: Sequence[HistoryTurn],
    user_text: str,
    entry_label: Optional[str],
    first_text: Optional[str] = None,
    scenarios: Sequence[Mapping[str, Any]] = (),
    index: Sequence[Mapping[str, Any]] = (),
    activities: Sequence[Mapping[str, Any]] = (),
    question_intents: Sequence[QuestionIntent] = (),
    instructions: Sequence[str] = (),
    system_prompt: str = SYSTEM_PROMPT,
) -> List[Dict[str, Any]]:
    """The full message list for one main call, in the order the module docstring gives.

    *scenarios*, *index* and *activities* are already rendered
    (:func:`scenario_records`, :func:`scenario_index`, :func:`activity_rows`).
    Nothing that varies by entry goes in blocks 1-2, and nothing that varies
    by conversation goes in block 3.
    """
    reference = {
        "question_intents": [
            {"id": intent.id, "asks_about": intent.asks_about} for intent in question_intents
        ],
    }
    entry = {
        "entry": {"id": state.get("entry_id"), "label": entry_label},
        "scenario_index": list(index),
        "activities": list(activities),
    }
    records = {
        "first_text": first_text,
        "scenario_records": list(scenarios),
    }
    current = {
        "state": {k: v for k, v in state.items() if k not in ("pending_choices", "session_id")},
        "pending_choices": state.get("pending_choices"),
    }
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        _block("REFERENCE", reference, cache=True),
        _block("ENTRY", entry, cache=True),
        _block("SCENARIO RECORDS", records, preamble=EXAMPLES_LABEL, cache=True),
        _block("STATE", current),
    ]
    messages.extend(bounded_history(history))
    messages.append({"role": "user", "content": user_text})
    for instruction in instructions:
        messages.append({"role": "system", "content": instruction})
    return messages

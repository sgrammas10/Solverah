"""Message assembly for the main call (spec section 7.1). Pure.

Wave 1 builds the SHAPE of the request, not its content: the system prompt
below is a placeholder that wave 2 replaces with Appendix A, and the retrieved
scenario records and activity rows are empty lists until retrieval exists. What
is decided here, and stays:

* the order -- system prompt, one context message (entry, state, scenarios,
  activities), the bounded conversation, the person's new message, then any
  instruction for a re-run;
* the history bound (:data:`MAX_HISTORY_TURNS`, :data:`MAX_HISTORY_MESSAGE_CHARS`);
* the two re-run instructions, which name what failed or what was escalated.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

__all__ = [
    "HistoryTurn",
    "MAX_HISTORY_MESSAGE_CHARS",
    "MAX_HISTORY_TURNS",
    "PLACEHOLDER_SYSTEM_PROMPT",
    "bounded_history",
    "build_main_messages",
    "escalation_instruction",
    "rerun_instruction",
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

#: Wave 2 replaces this with Appendix A. Kept short and honest on purpose: it is
#: never sent to a real model, because wave 1 has no adapter.
PLACEHOLDER_SYSTEM_PROMPT = (
    "You are Solverah's Guided Entry conversation partner. (Wave 1 placeholder: "
    "the governed system prompt is not built yet.) Return only the JSON object "
    "described in the schema."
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


def build_main_messages(
    *,
    state: Mapping[str, Any],
    history: Sequence[HistoryTurn],
    user_text: str,
    entry_label: Optional[str],
    scenarios: Sequence[Mapping[str, Any]] = (),
    activities: Sequence[Mapping[str, Any]] = (),
    instructions: Sequence[str] = (),
    system_prompt: str = PLACEHOLDER_SYSTEM_PROMPT,
) -> List[Dict[str, str]]:
    """The full message list for one main call."""
    context = {
        "entry": {"id": state.get("entry_id"), "label": entry_label},
        "state": {k: v for k, v in state.items() if k != "pending_choices"},
        "pending_choices": state.get("pending_choices"),
        "scenarios": list(scenarios),
        "activities": list(activities),
    }
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {
            "role": "system",
            "content": "CONTEXT (internal, never shown to the person):\n"
            + json.dumps(context, ensure_ascii=False, sort_keys=True),
        },
    ]
    messages.extend(bounded_history(history))
    messages.append({"role": "user", "content": user_text})
    for instruction in instructions:
        messages.append({"role": "system", "content": instruction})
    return messages

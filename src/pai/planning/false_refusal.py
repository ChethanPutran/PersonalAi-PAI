"""A reply that says "I can't" although a tool for it was offered: look again, once (ISS-0493).

The planner may answer that something cannot be done while the tools chosen for this very request are in front of it
("I can't send messages to your phone", with `notifications.send` offered). Nothing checked such a plan: a reply is
always a valid one. The rule reads only the words of the plan's own reply and what capability retrieval chose, so it
costs a model call only when both disagree, and a second "I can't" is believed. Pure: no model, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from pai.planning.capability_select import ALWAYS_PREFIXES
from pai.planning.models import TaskSpec

#: how much of the reply is read: a refusal opens with it; further on, "I can't" is usually about a detail
_OPENING_CHARS = 200
_REPLY = "chat.reply"
_REFUSAL = re.compile(
    r"\b(?:i|we)(?:\s+(?:can\s?not|can't|am\s+(?:not\s+able|unable)\s+to|do\s+not\s+have|don't\s+have)"
    r"|'m\s+(?:not\s+able|unable)\s+to)\b",
    re.IGNORECASE,
)


def chosen_for_request(selected: Collection[str], sticky: Collection[str]) -> list[str]:
    """The tools retrieval chose for this request: not the ones always offered, nor those kept from the last one."""
    return sorted(c for c in selected if not c.startswith(ALWAYS_PREFIXES) and c not in sticky)


def opens_with_refusal(words: str) -> bool:
    """Does this reply start by saying that something cannot be done?"""
    return bool(_REFUSAL.search(words[:_OPENING_CHARS].replace("\u2019", "'")))


def is_refusal(tasks: Sequence[TaskSpec]) -> bool:
    """Is the whole plan a reply that says "I can't"?"""
    if not tasks or any(task.capability != _REPLY for task in tasks):
        return False
    return opens_with_refusal(" ".join(v for task in tasks for v in task.parameters.values() if isinstance(v, str)))


def refusal_feedback(tasks: Sequence[TaskSpec], chosen: Sequence[str], found: Sequence[str] = ()) -> str | None:
    """What to tell the planner when its whole plan is an "I can't" although a tool may fit; None = nothing odd.

    ``chosen``: tools picked for the request that it was shown. ``found``: tools it was not shown, which a search turned
    up (``tool_search``). The reply's own text is not repeated: it may quote content from elsewhere."""
    if not (chosen or found) or not is_refusal(tasks):
        return None
    said = []
    if chosen:
        said.append(f"tools chosen for this request are in the capability list: {', '.join(chosen)}")
    if found:
        said.append(f"these tools were not shown before and are in it now: {', '.join(found)}")
    return (
        f"The plan only replies that this cannot be done, but {'; and '.join(said)}. If one of them does what the user "
        "asks, or a useful part of it, plan that step. If none does, reply again and say what is missing."
    )

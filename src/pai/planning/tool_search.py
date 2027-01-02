"""Search the tools the planner was NOT shown (PAI-ORCH-041).

The planner sees a short list when capability retrieval is on. Two things search the rest of it: code, before an "I can't"
is believed, and the planner itself, which may answer ``{"find_tools": "..."}`` (JSON plans). The search only ever looks
in the list a plan is checked against, so finding a tool never widens what the user may do.

Pure apart from the meaning index: no model chooses here, and the search words are used for matching only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.planning.capability_index import CapabilityIndex, parts_of
from pai.planning.tool_pick import MAX_PARTS, family_of, found_by_search, with_companions, without_paths

#: The key of the planner's answer that asks for tools.
FIND_TOOLS = "find_tools"
_MAX_WORDS = 200
_MAX_FAMILIES = 40
_MAX_FAMILY_NAME = 32
_NOT_A_NAME = re.compile(r"[^a-z0-9_]+")


class SearchAskedBy(StrEnum):
    """Who asked for a search (``tool_search_by`` in the trace)."""

    CODE = "code"
    MODEL = "model"


class ToolSearchSettings(BaseModel):
    """``orchestration.tool_search_*``, as the planner uses them."""

    model_config = ConfigDict(frozen=True)

    on_refusal: bool = False
    by_planner: bool = False
    limit: int = Field(default=5, ge=1)
    max_asks: int = Field(default=2, ge=1)


async def search_hidden(
    words: str,
    capabilities: Mapping[str, Mapping[str, Any]],
    shown: Collection[str],
    *,
    index: CapabilityIndex | None,
    limit: int,
) -> list[str]:
    """The hidden tools that fit ``words``, best first: at most ``limit``, then the tools those are used with.

    An empty list means nothing fits well enough; it is never "show everything". ``index`` None (or not ready): by words
    alone."""
    hidden = {name: entry for name, entry in capabilities.items() if name not in shown}
    if not hidden or not words.strip():
        return []
    parts = parts_of(without_paths(words), MAX_PARTS)
    similarities = None
    if index is not None:
        similarities, _ = await index.tool_similarities(parts, capabilities)
    best = found_by_search(parts, hidden, similarities=similarities)[:limit]
    return best + sorted(with_companions(best, hidden) - set(best))


def hidden_family_names(capabilities: Iterable[str], shown: Collection[str]) -> list[str]:
    """The families with no shown tool, as names that are safe to write into a prompt (a server a user added names its
    own)."""
    families = {family_of(c) for c in capabilities} - {family_of(c) for c in shown}
    names = sorted({_NOT_A_NAME.sub("", family.lower())[:_MAX_FAMILY_NAME] for family in families} - {""})
    return names[:_MAX_FAMILIES]


def asked_for(answer: str) -> str | None:
    """What the planner's answer asks to be found; None when the answer is anything else (a plan above all)."""
    text = answer.strip()
    if text.startswith("```"):
        text = "\n".join(line for line in text.splitlines() if not line.startswith("```")).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if isinstance(parsed, list) and len(parsed) == 1:
        parsed = parsed[0]
    if not isinstance(parsed, dict) or set(parsed) != {FIND_TOOLS}:
        return None
    words = parsed[FIND_TOOLS]
    return " ".join(words.split())[:_MAX_WORDS] if isinstance(words, str) and words.strip() else None


def found_note(found: Collection[str]) -> str:
    """What the planner is told after it asked."""
    if not found:
        return "TOOLS SEARCH: nothing else fits. Plan with the tools above, or say what is missing."
    return f"TOOLS FOUND FOR YOUR SEARCH (described above now): {', '.join(found)}. Answer with the plan."

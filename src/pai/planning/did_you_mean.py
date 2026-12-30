"""Nearest real capability ids for one the planner invented (``maps.find`` -> ``maps.search_places``).

The planning model sometimes writes an id that does not exist, mostly on long plans. The re-plan feedback then names
the closest ids that DO exist so the retry converges instead of inventing another one. This only ever produces TEXT
for the model: the id is never rewritten in the plan, because a guessed id that ran would be an unverified action.
Pure and offline.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher

#: how many suggestions the feedback carries
MAX_SUGGESTIONS = 3
#: a candidate from ANOTHER family must score at least this to be offered (the family itself is never a guess)
FOREIGN_MIN_SCORE = 0.5
#: weight of word overlap against character similarity
_TOKEN_WEIGHT = 0.6

#: said instead of a suggestion when no real id is close to the one the model wrote
NO_SUCH_TOOL_ADVICE = (
    "Use only ids from the capability list. When none of them does this step, leave the step out and let the reply "
    "say that part cannot be done."
)

_SPLIT = re.compile(r"[._\-\s]+")

#: words a model uses for the word the registry uses (one canonical word per group, tried both ways)
_SYNONYMS = {
    "find": "search",
    "lookup": "search",
    "locate": "search",
    "query": "search",
    "fetch": "get",
    "retrieve": "get",
    "show": "get",
    "view": "read",
    "open": "read",
    "make": "create",
    "add": "create",
    "new": "create",
    "save": "write",
    "remove": "delete",
    "erase": "delete",
    "ls": "list",
    "send": "send",
    "run": "exec",
    "execute": "exec",
    "route": "directions",
}


def _tokens(capability_id: str) -> set[str]:
    return {_SYNONYMS.get(t, t) for t in _SPLIT.split(capability_id.lower()) if t}


def _score(wanted: str, real: str) -> float:
    a, b = _tokens(wanted), _tokens(real)
    overlap = len(a & b) / len(a | b) if a | b else 0.0
    chars = SequenceMatcher(None, wanted.lower(), real.lower()).ratio()
    return _TOKEN_WEIGHT * overlap + (1 - _TOKEN_WEIGHT) * chars


def nearest_capability_ids(wanted: str, available: Iterable[str], limit: int = MAX_SUGGESTIONS) -> list[str]:
    """Up to ``limit`` real ids closest to ``wanted``: the same family (text before the first dot) first, ranked by
    word overlap and character similarity, then other families only when they are really close."""
    family = wanted.split(".", 1)[0].lower()
    same: list[tuple[float, str]] = []
    other: list[tuple[float, str]] = []
    for real in available:
        if real == wanted:
            continue
        score = _score(wanted, real)
        if real.split(".", 1)[0].lower() == family:
            same.append((score, real))
        elif score >= FOREIGN_MIN_SCORE:
            other.append((score, real))
    ranked = [real for _, real in sorted(same, key=lambda s: (-s[0], s[1]))]
    ranked += [real for _, real in sorted(other, key=lambda s: (-s[0], s[1]))]
    return ranked[: max(limit, 0)]


def did_you_mean(wanted: str, available: Iterable[str], limit: int = MAX_SUGGESTIONS) -> str:
    """The sentence for the re-plan feedback ('' when nothing is close)."""
    names = nearest_capability_ids(wanted, available, limit)
    if not names:
        return ""
    return (
        f"Did you mean {' or '.join(repr(n) for n in names)}? Use only ids from the capability list; never invent one."
    )

"""Find one of the user's own things by id OR by the name they gave it.

A planner never knows a generated id (a UUID): trace 74ab03249dc9 asked to delete a reminder with the made-up id
`stretch_reminder_30_minutes`. Every capability that acts on one stored thing (schedule, note, agent, watch) resolves
its id parameter through `resolve_ref`: an exact id wins; else exactly ONE item whose name matches (case, spaces and
punctuation ignored); several matches are an error that lists them (nothing is touched), none is "not found".
Only the caller's own items are ever passed in, so another user's item can never match.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable
from typing import TypeVar

T = TypeVar("T")


_WORD_PARTS = frozenset("LMN")  # Unicode categories: letters, marks, numbers


class AmbiguousRef(ValueError):
    """More than one item has that name."""


def norm(text: object) -> str:
    """'Stretch reminder', 'stretch_reminder' and 'STRETCH  reminder!' are the same name."""
    folded = unicodedata.normalize("NFC", str(text or "").casefold())
    # Letters, their marks and digits of EVERY script count: a name written in Hindi or Kannada is a name too.
    return " ".join("".join(c if unicodedata.category(c)[0] in _WORD_PARTS else " " for c in folded).split())


def resolve_ref[T](
    ref: object, items: Iterable[T], *, id_of: Callable[[T], str], name_of: Callable[[T], str], noun: str = "item"
) -> T | None:
    """The item whose id is `ref`, else the single item named `ref`; None when nothing matches."""
    rows = list(items)
    text = str(ref or "")
    for it in rows:
        if id_of(it) == text:
            return it
    wanted = norm(text)
    if not wanted:
        return None
    hits = [it for it in rows if norm(name_of(it)) == wanted]
    if len(hits) > 1:
        listing = ", ".join(f"{name_of(i)} ({id_of(i)})" for i in hits[:5])
        raise AmbiguousRef(f"More than one {noun} is called '{text}': {listing}. Use its id.")
    return hits[0] if hits else None

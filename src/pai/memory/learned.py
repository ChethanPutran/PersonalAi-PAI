"""Everything PAI has learned about how a user's requests go wrong, to be seen and forgotten (PAI-MEM-014 5.3)."""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import BaseModel

from pai.memory.known_names import KnownName, KnownNames
from pai.memory.procedural import ProceduralMemory
from pai.memory.repair_lessons import RepairLesson, RepairLessons, describe
from pai.planning.lessons import HINTS


class LearnedKind(StrEnum):
    LESSON = "lesson"  # what repaired a step
    PITFALL = "pitfall"  # what an earlier plan for this kind of request got wrong
    NAME = "name"  # a word the user confirmed for a value


class Learned(BaseModel):
    kind: LearnedKind
    id: str
    text: str  # written by code


def lesson_id(lesson: RepairLesson) -> str:
    return _digest(lesson.capability, lesson.parameter, lesson.failure_class.value)


async def learned_by(
    user_id: str, lessons: RepairLessons | None, procedures: ProceduralMemory, names: KnownNames | None = None
) -> list[Learned]:
    """Lessons first, then the plan mistakes kept per kind of request. Shown also while learning is switched off."""
    found = [
        Learned(kind=LearnedKind.LESSON, id=lesson_id(x), text=describe(x))
        for x in (await lessons.lessons(user_id) if lessons is not None else [])
    ]
    found += [
        Learned(kind=LearnedKind.NAME, id=n.id, text=describe_name(n))
        for n in (await names.names(user_id) if names is not None else [])
    ]
    for pattern, codes in await procedures.pitfalls_of(user_id):
        found.append(
            Learned(
                kind=LearnedKind.PITFALL,
                id=_digest(pattern),
                text=f"For requests like “{pattern}”: " + "; ".join(HINTS[c] for c in codes) + ".",
            )
        )
    return found


async def forget_learned(
    user_id: str,
    lessons: RepairLessons | None,
    procedures: ProceduralMemory,
    kind: LearnedKind | None = None,
    item_id: str | None = None,
    names: KnownNames | None = None,
) -> int:
    """Forget one entry, or everything when ``kind`` is None. Returns how many were forgotten."""
    gone = 0
    if kind in (None, LearnedKind.LESSON) and lessons is not None:
        if item_id is None:
            gone += await lessons.forget_user(user_id)
        else:
            for lesson in await lessons.lessons(user_id):
                if lesson_id(lesson) == item_id:
                    gone += await lessons.forget(user_id, lesson)
    if kind in (None, LearnedKind.PITFALL):
        for pattern, _ in await procedures.pitfalls_of(user_id):
            if item_id is None or _digest(pattern) == item_id:
                gone += await procedures.forget_pitfalls(user_id, pattern)
    if kind in (None, LearnedKind.NAME) and names is not None:
        if item_id is None:
            gone += await names.forget_user(user_id)
        else:
            gone += await names.forget(user_id, item_id)
    return gone


def describe_name(name: KnownName) -> str:
    stale = " (not found last time, so not used)" if name.stale else ""
    return f"“{name.phrase}” means {name.value} ({name.family} {name.parameter}){stale}."


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:24]

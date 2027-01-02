"""Everything PAI has learned about how a user's requests go wrong, to be seen and forgotten (PAI-MEM-014 5.3)."""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import BaseModel

from pai.memory.procedural import ProceduralMemory
from pai.memory.repair_lessons import RepairLesson, RepairLessons, describe
from pai.planning.lessons import HINTS


class LearnedKind(StrEnum):
    LESSON = "lesson"  # what repaired a step
    PITFALL = "pitfall"  # what an earlier plan for this kind of request got wrong


class Learned(BaseModel):
    kind: LearnedKind
    id: str
    text: str  # written by code


def lesson_id(lesson: RepairLesson) -> str:
    return _digest(lesson.capability, lesson.parameter, lesson.failure_class.value)


async def learned_by(user_id: str, lessons: RepairLessons | None, procedures: ProceduralMemory) -> list[Learned]:
    """Lessons first, then the plan mistakes kept per kind of request. Shown also while learning is switched off."""
    found = [
        Learned(kind=LearnedKind.LESSON, id=lesson_id(x), text=describe(x))
        for x in (await lessons.lessons(user_id) if lessons is not None else [])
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
    return gone


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:24]

"""What repaired a step, kept so that the next plan is right (PAI-MEM-014 5.1, phase R2).

A lesson holds ids and codes only: capability, parameter name, failure class and the tools that were looked with.
No value, message or result is ever stored, so nothing a tool, file or model wrote can become memory this way.
Lessons are hints for the planner and the repairer: they run nothing and change no approval.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.config.models.memory import LearningConfig
from pai.storage.models import RepairLessonModel
from pai.tasks.failure import FailureClass

MAX_LOOKS = 3
MAX_SOURCES = 50
MAX_HINTS = 3
_CAPABILITY = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)+")
_PARAMETER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")

#: The classes that say something about a value. A permission denial, a timeout or a lost device never does.
_WHAT_HAPPENED = {
    FailureClass.MISSING_DEPENDENCY: "was often not found",
    FailureClass.INVALID_INPUT: "was often rejected",
    FailureClass.VERIFICATION_FAILED: "often gave an empty or wrong result",
}


class RepairLesson(BaseModel):
    capability: str
    parameter: str
    failure_class: FailureClass
    looked_with: list[str]
    helped: int
    missed_in_a_row: int


def render_hints(lessons: Sequence[RepairLesson], name_of: Callable[[str], str] = str) -> str:
    """The lines a planner reads, written by code. ``name_of`` gives the name a capability has in that prompt."""
    lines = []
    for lesson in lessons:
        looks = " and ".join(f"`{name_of(c)}`" for c in lesson.looked_with)
        lines.append(
            f"- `{name_of(lesson.capability)}`: `{lesson.parameter}` {_WHAT_HAPPENED[lesson.failure_class]}. "
            f"Run {looks} first and take the value from its result."
        )
    return "\n".join(lines)


def describe(lesson: RepairLesson) -> str:
    """The lesson in words, for the person it is about."""
    return (
        f"{lesson.capability}: “{lesson.parameter}” {_WHAT_HAPPENED[lesson.failure_class]}, "
        f"so PAI looks with {' and '.join(lesson.looked_with)} first (worked {lesson.helped} "
        f"{'time' if lesson.helped == 1 else 'times'})."
    )


class RepairLessons:
    """The lessons of every user. Each read and write takes the user id."""

    def __init__(
        self,
        config: LearningConfig,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.config = config
        self._sessions = sessions
        self._clock = clock

    @property
    def enabled(self) -> bool:
        return self.config.repair_lessons

    def apply_config(self, config: LearningConfig) -> None:
        self.config = config

    # ------------------------------------------------------------------ writing
    async def remember(
        self,
        user_id: str,
        *,
        capability: str,
        parameter: str,
        failure_class: FailureClass,
        looked_with: Iterable[str],
        session_id: str | None,
    ) -> bool:
        """A repair worked. False when there is nothing to learn from it."""
        _require(user_id)
        looks = [c for c in dict.fromkeys(looked_with) if _CAPABILITY.fullmatch(c)][:MAX_LOOKS]
        if not (
            self.enabled
            and looks
            and failure_class in _WHAT_HAPPENED
            and _CAPABILITY.fullmatch(capability)
            and _PARAMETER.fullmatch(parameter)
        ):
            return False
        now = self._clock()
        async with self._sessions() as db:
            key = (user_id, capability, parameter, failure_class.value)
            row = await db.get(RepairLessonModel, key)
            if row is None:
                row = RepairLessonModel(
                    user_id=user_id,
                    capability=capability,
                    parameter=parameter,
                    failure_class=failure_class.value,
                    helped=0,
                    missed_in_a_row=0,
                    sources=[],
                )
                db.add(row)
            row.looked_with = looks
            row.helped += 1
            if session_id:
                row.sources = [*[s for s in row.sources if s != session_id], session_id][-MAX_SOURCES:]
            row.last_used_at = now
            await db.flush()
            await self._prune(db, user_id, now)
            await db.commit()
        return True

    async def observe(
        self, user_id: str, *, failed: Iterable[tuple[str, FailureClass]] = (), worked: Iterable[str] = ()
    ) -> None:
        """How steps went. A lesson that was given and did not prevent its failure often enough in a row is dropped."""
        _require(user_id)
        if not self.enabled:
            return
        failures, successes = set(failed), set(worked)
        if not failures and not successes:
            return
        async with self._sessions() as db:
            rows = await db.scalars(
                select(RepairLessonModel).where(
                    RepairLessonModel.user_id == user_id,
                    RepairLessonModel.helped >= self.config.hint_after_repairs,  # only those were given
                    RepairLessonModel.capability.in_(successes | {c for c, _ in failures}),
                )
            )
            for row in rows.all():
                if (row.capability, FailureClass(row.failure_class)) in failures:
                    row.missed_in_a_row += 1
                    if row.missed_in_a_row >= self.config.drop_after_misses:
                        await db.delete(row)
                elif row.capability in successes:
                    row.missed_in_a_row = 0
            await db.commit()

    # ------------------------------------------------------------------ reading
    async def hints(self, user_id: str, shown: Iterable[str]) -> list[RepairLesson]:
        """The lessons to tell the planner: only for tools it is shown, and only after they helped more than once."""
        _require(user_id)
        if not self.enabled:
            return []
        shown = set(shown)
        found = [
            lesson
            for lesson in await self.lessons(user_id)
            if lesson.helped >= self.config.hint_after_repairs and lesson.capability in shown
        ]
        return found[:MAX_HINTS]

    async def looks_for(self, user_id: str, capability: str) -> list[str]:
        """The tools that helped repair ``capability`` before, for the repairer to offer first."""
        _require(user_id)
        if not self.enabled:
            return []
        return list(
            dict.fromkeys(
                c for le in await self.lessons(user_id) if le.capability == capability for c in le.looked_with
            )
        )

    async def lessons(self, user_id: str) -> list[RepairLesson]:
        """The user's lessons that are still used, most helpful first."""
        _require(user_id)
        since = self._clock() - timedelta(days=self.config.unused_days)
        async with self._sessions() as db:
            rows = await db.scalars(
                select(RepairLessonModel)
                .where(RepairLessonModel.user_id == user_id, RepairLessonModel.last_used_at >= since)
                .order_by(RepairLessonModel.helped.desc(), RepairLessonModel.capability, RepairLessonModel.parameter)
            )
            return [_lesson(row) for row in rows.all()]

    # ------------------------------------------------------------------ forgetting
    async def forget_session(self, user_id: str, session_id: str) -> int:
        """Take a deleted chat out of the sources; a lesson no other chat taught is deleted. Returns those deleted."""
        _require(user_id)
        gone = 0
        async with self._sessions() as db:
            rows = await db.scalars(select(RepairLessonModel).where(RepairLessonModel.user_id == user_id))
            for row in rows.all():
                if session_id not in row.sources:
                    continue
                row.sources = [s for s in row.sources if s != session_id]
                if not row.sources:
                    await db.delete(row)
                    gone += 1
            await db.commit()
        return gone

    async def forget(self, user_id: str, lesson: RepairLesson) -> int:
        """The user forgets one lesson."""
        _require(user_id)
        async with self._sessions() as db:
            row = await db.get(
                RepairLessonModel, (user_id, lesson.capability, lesson.parameter, lesson.failure_class.value)
            )
            if row is None:
                return 0
            await db.delete(row)
            await db.commit()
        return 1

    async def forget_user(self, user_id: str) -> int:
        _require(user_id)
        async with self._sessions() as db:
            result = await db.execute(delete(RepairLessonModel).where(RepairLessonModel.user_id == user_id))
            await db.commit()
        return int(getattr(result, "rowcount", 0) or 0)

    async def _prune(self, db: AsyncSession, user_id: str, now: datetime) -> None:
        since = now - timedelta(days=self.config.unused_days)
        await db.execute(
            delete(RepairLessonModel).where(
                RepairLessonModel.user_id == user_id, RepairLessonModel.last_used_at < since
            )
        )
        extra = await db.scalars(
            select(RepairLessonModel)
            .where(RepairLessonModel.user_id == user_id)
            .order_by(RepairLessonModel.last_used_at.desc())
            .offset(self.config.max_per_user)
        )
        for row in extra.all():
            await db.delete(row)


def _require(user_id: str) -> None:
    if not user_id:
        raise ValueError("user_id is required")


def _lesson(row: RepairLessonModel) -> RepairLesson:
    return RepairLesson(
        capability=row.capability,
        parameter=row.parameter,
        failure_class=FailureClass(row.failure_class),
        looked_with=list(row.looked_with),
        helped=row.helped,
        missed_in_a_row=row.missed_in_a_row,
    )


__all__ = ["MAX_HINTS", "RepairLesson", "RepairLessons", "describe", "render_hints"]

"""Persistence of skills and their runs. Every read and write names the owning user, so one user can never see or
change another's."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from pai.common.enums.skills import SkillRunStatus
from pai.skills.files import BUILTIN_ID_PREFIX
from pai.skills.models import SkillUse
from pai.storage.models import SkillModel, SkillOffModel, SkillRunModel

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

    from pai.skills.models import SkillDraft


def _runs_that(status: SkillRunStatus) -> ColumnElement[int]:
    return func.coalesce(func.sum(case((SkillRunModel.status == status.value, 1), else_=0)), 0)


#: how a group of runs went, in the order of ``SkillUse``
_USE = (
    func.count(func.distinct(SkillRunModel.user_id)),
    func.count(),
    _runs_that(SkillRunStatus.COMPLETED),
    _runs_that(SkillRunStatus.FAILED),
)


def _use(counts: Sequence[Any]) -> SkillUse:
    users, runs, completed, failed = counts
    return SkillUse(users=users, runs=runs, completed=completed, failed=failed)


class SkillLimitError(Exception):
    """The user already keeps the most skills allowed."""


class SkillNameTakenError(Exception):
    """The user already has a skill with this short name."""


def _columns(draft: SkillDraft) -> dict[str, Any]:
    return draft.model_dump(mode="json", by_alias=True)


class SkillRepository:
    """Skills and skill runs of one database session. The caller commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ---------------------------------------------------------------- skills

    async def list_for_user(self, user_id: str) -> list[SkillModel]:
        """The user's skills by name."""
        stmt = select(SkillModel).where(SkillModel.user_id == user_id).order_by(SkillModel.name)
        return list((await self._session.execute(stmt)).scalars().all())

    async def get(self, user_id: str, skill_id: str) -> SkillModel | None:
        """The user's skill; None when it is not theirs or does not exist."""
        stmt = select(SkillModel).where(SkillModel.id == skill_id, SkillModel.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_slug(self, user_id: str, slug: str) -> SkillModel | None:
        """The user's skill with this short name."""
        stmt = select(SkillModel).where(SkillModel.slug == slug, SkillModel.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def switched_off(self, user_id: str) -> set[str]:
        """The built-in skills this user switched off."""
        stmt = select(SkillOffModel.skill_id).where(SkillOffModel.user_id == user_id)
        return set((await self._session.execute(stmt)).scalars().all())

    async def switch_builtin(self, user_id: str, skill_id: str, enabled: bool) -> None:
        """Switch a built-in skill on or off for one user."""
        off = SkillOffModel(user_id=user_id, skill_id=skill_id)
        if not enabled:
            await self._session.merge(off)
            return
        await self._session.execute(
            delete(SkillOffModel).where(SkillOffModel.user_id == user_id, SkillOffModel.skill_id == skill_id)
        )

    async def create(
        self, user_id: str, slug: str, draft: SkillDraft, *, limit: int, copy_of: tuple[str, int] | None = None
    ) -> SkillModel:
        """Store a new skill; ``copy_of``: the built-in skill and version it was copied from. ``SkillLimitError`` at ``limit``, ``SkillNameTakenError`` when the short name is used."""
        count = await self._session.execute(
            select(func.count()).select_from(SkillModel).where(SkillModel.user_id == user_id)
        )
        if count.scalar_one() >= limit:
            raise SkillLimitError(limit)
        if await self.get_by_slug(user_id, slug) is not None:
            raise SkillNameTakenError(slug)
        now = datetime.now(UTC)
        row = SkillModel(
            id=uuid4().hex, user_id=user_id, slug=slug, version=1, created_at=now, updated_at=now, **_columns(draft)
        )
        row.forked_from, row.forked_from_version = copy_of or (None, None)
        self._session.add(row)
        await self._session.flush()
        return row

    async def update(self, row: SkillModel, slug: str, draft: SkillDraft) -> SkillModel:
        """Replace a skill's content with the next version. ``SkillNameTakenError`` when the new short name is used."""
        if slug != row.slug and await self.get_by_slug(row.user_id, slug) is not None:
            raise SkillNameTakenError(slug)
        row.slug = slug
        for name, value in _columns(draft).items():
            setattr(row, name, value)
        row.version += 1
        row.updated_at = datetime.now(UTC)
        await self._session.flush()
        return row

    async def delete(self, user_id: str, skill_id: str) -> bool:
        """Delete one of the user's skills and the records of its runs; False when it is not theirs."""
        result = await self._session.execute(
            delete(SkillModel).where(SkillModel.id == skill_id, SkillModel.user_id == user_id)
        )
        if not cast("CursorResult[Any]", result).rowcount:
            return False
        await self._session.execute(
            delete(SkillRunModel).where(SkillRunModel.skill_id == skill_id, SkillRunModel.user_id == user_id)
        )
        return True

    # ---------------------------------------------------------------- runs

    async def add_run(self, row: SkillRunModel) -> None:
        """Record a run that starts now."""
        self._session.add(row)
        await self._session.flush()

    async def set_run(
        self,
        run_id: str,
        *,
        status: SkillRunStatus | None = None,
        current_step: int | None = None,
        finished_at: datetime | None = None,
    ) -> None:
        """Change what is given of a run (a run going on again has no end, so ``running`` clears ``finished_at``)."""
        values: dict[str, Any] = {}
        if status is not None:
            waiting = status is SkillRunStatus.WAITING
            since = datetime.now(UTC) if waiting else None
            values |= {"status": status.value, "finished_at": finished_at, "waiting_since": since}
        if current_step is not None:
            values["current_step"] = current_step
        if values:
            await self._session.execute(update(SkillRunModel).where(SkillRunModel.id == run_id).values(**values))

    async def list_runs(self, user_id: str, *, skill_id: str | None = None, limit: int = 50) -> list[SkillRunModel]:
        """The user's runs, newest first."""
        stmt = select(SkillRunModel).where(SkillRunModel.user_id == user_id)
        if skill_id is not None:
            stmt = stmt.where(SkillRunModel.skill_id == skill_id)
        stmt = stmt.order_by(SkillRunModel.started_at.desc()).limit(limit)
        return list((await self._session.execute(stmt)).scalars().all())

    async def last_runs(self, user_id: str) -> dict[str, SkillRunModel]:
        """skill id -> its newest run."""
        newest = (
            select(SkillRunModel.skill_id, func.max(SkillRunModel.started_at).label("at"))
            .where(SkillRunModel.user_id == user_id)
            .group_by(SkillRunModel.skill_id)
            .subquery()
        )
        stmt = (
            select(SkillRunModel)
            .join(newest, (SkillRunModel.skill_id == newest.c.skill_id) & (SkillRunModel.started_at == newest.c.at))
            .where(SkillRunModel.user_id == user_id)
        )
        return {row.skill_id: row for row in (await self._session.execute(stmt)).scalars().all()}

    async def use_by_version(self, user_id: str) -> dict[tuple[str, int], SkillUse]:
        """(skill id, version) -> how the user's runs of it went."""
        key = (SkillRunModel.skill_id, SkillRunModel.skill_version)
        rows = await self._session.execute(select(*key, *_USE).where(SkillRunModel.user_id == user_id).group_by(*key))
        return {(row[0], row[1]): _use(row[2:]) for row in rows}

    async def use_of_builtin(self) -> dict[str, SkillUse]:
        """Built-in skill id -> how every account's runs of it went."""
        rows = await self._session.execute(
            select(SkillRunModel.skill_id, *_USE)
            .where(SkillRunModel.skill_id.startswith(BUILTIN_ID_PREFIX, autoescape=True))
            .group_by(SkillRunModel.skill_id)
        )
        return {row[0]: _use(row[1:]) for row in rows}

    async def use_of_own(self) -> SkillUse:
        """How the runs of all skills people wrote themselves went, in total."""
        rows = await self._session.execute(
            select(*_USE).where(~SkillRunModel.skill_id.startswith(BUILTIN_ID_PREFIX, autoescape=True))
        )
        return _use(rows.one())

    async def count_own(self) -> int:
        """How many skills people stored."""
        return int((await self._session.execute(select(func.count()).select_from(SkillModel))).scalar_one())

    async def count_switched_off(self) -> dict[str, int]:
        """Built-in skill id -> how many accounts switched it off."""
        stmt = select(SkillOffModel.skill_id, func.count()).group_by(SkillOffModel.skill_id)
        return {row[0]: row[1] for row in await self._session.execute(stmt)}

    async def count_copies(self) -> dict[str, int]:
        """Built-in skill id -> how many accounts have their own copy."""
        source = SkillModel.forked_from
        stmt = select(source, func.count()).where(source.is_not(None)).group_by(source)
        return {str(row[0]): row[1] for row in await self._session.execute(stmt)}

    async def waiting_run(
        self, user_id: str, *, session_id: str | None = None, skill_id: str | None = None
    ) -> SkillRunModel | None:
        """The newest run that waits for its user: of ``skill_id`` in any chat, or else of the chat ``session_id``."""
        stmt = select(SkillRunModel).where(
            SkillRunModel.user_id == user_id,
            SkillRunModel.status == SkillRunStatus.WAITING.value,
            SkillRunModel.skill_id == skill_id if skill_id is not None else SkillRunModel.session_id == session_id,
        )
        return (await self._session.execute(stmt.order_by(SkillRunModel.waiting_since.desc()).limit(1))).scalar()

    async def claim_waiting(self, run_id: str, status: SkillRunStatus, *, session_id: str | None = None) -> bool:
        """Move a run from waiting to ``status``, once: of two answers only the first gets True. ``session_id``: the chat
        it goes on in, where a later checkpoint is answered."""
        ended = datetime.now(UTC) if status is not SkillRunStatus.RUNNING else None
        values: dict[str, Any] = {"status": status.value, "waiting_since": None, "finished_at": ended}
        if session_id is not None:
            values["session_id"] = session_id
        moved = await self._session.execute(
            update(SkillRunModel)
            .where(SkillRunModel.id == run_id, SkillRunModel.status == SkillRunStatus.WAITING.value)
            .values(**values)
        )
        return bool(cast("CursorResult[Any]", moved).rowcount)

    async def stop_waiting_since(self, before: datetime) -> None:
        """End the runs that have waited since before ``before``."""
        await self._session.execute(
            update(SkillRunModel)
            .where(SkillRunModel.status == SkillRunStatus.WAITING.value, SkillRunModel.waiting_since < before)
            .values(status=SkillRunStatus.STOPPED.value, waiting_since=None, finished_at=datetime.now(UTC))
        )

    async def prune_runs(self, before: datetime) -> None:
        """Delete the records of runs that started before ``before``."""
        await self._session.execute(delete(SkillRunModel).where(SkillRunModel.started_at < before))

    async def stop_running(self) -> None:
        """Runs still marked running belong to a server process that is gone."""
        await self._session.execute(
            update(SkillRunModel)
            .where(SkillRunModel.status == SkillRunStatus.RUNNING.value)
            .values(status=SkillRunStatus.STOPPED.value, finished_at=datetime.now(UTC))
        )

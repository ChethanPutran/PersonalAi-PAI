"""Suggestions and levels in the main database. Every read and write names the user."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.storage.models import SuggestionLevelModel, SuggestionModel
from pai.suggestions.models import (
    ChangedBy,
    LevelSettings,
    QuietHours,
    Subject,
    Suggestion,
    SuggestionKind,
    SuggestionLevel,
    SuggestionState,
)

_QUIET = "quiet_hours"  # the row of `suggestion_levels` that holds the quiet hours, as "start-end"


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _view(row: SuggestionModel, now: datetime) -> Suggestion:
    state = SuggestionState(row.state)
    if state is SuggestionState.OPEN and _aware(row.expires_at) <= now:
        state = SuggestionState.EXPIRED
    return Suggestion(
        id=row.id,
        user_id=row.user_id,
        kind=SuggestionKind(row.kind),
        subject_type=Subject(row.subject_type),
        subject_id=row.subject_id,
        title=row.title,
        request_text=row.request_text,
        state=state,
        created_at=_aware(row.created_at),
        expires_at=_aware(row.expires_at),
        request_id=row.request_id,
    )


class SuggestionStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def add(
        self,
        user_id: str,
        *,
        kind: SuggestionKind,
        subject_type: Subject,
        subject_id: str,
        title: str,
        request_text: str,
        now: datetime,
        expires: timedelta,
        keep: timedelta,
    ) -> Suggestion:
        """Store one; what is older than ``keep`` goes."""
        row = SuggestionModel(
            id=uuid4().hex,
            user_id=user_id,
            kind=kind.value,
            subject_type=subject_type.value,
            subject_id=subject_id,
            title=title,
            request_text=request_text,
            state=SuggestionState.OPEN.value,
            created_at=now,
            expires_at=now + expires,
        )
        async with self._sessions() as session:
            await session.execute(
                delete(SuggestionModel).where(
                    SuggestionModel.user_id == user_id, SuggestionModel.created_at < now - keep
                )
            )
            session.add(row)
            await session.commit()
        return _view(row, now)

    async def told_since(self, user_id: str, kind: SuggestionKind, subject_id: str, since: datetime) -> bool:
        async with self._sessions() as session:
            stmt = select(func.count()).where(
                SuggestionModel.user_id == user_id,
                SuggestionModel.kind == kind.value,
                SuggestionModel.subject_id == subject_id,
                SuggestionModel.created_at >= since,
            )
            return bool((await session.execute(stmt)).scalar_one())

    async def offers_since(self, user_id: str, since: datetime) -> int:
        async with self._sessions() as session:
            stmt = select(func.count()).where(
                SuggestionModel.user_id == user_id,
                SuggestionModel.request_text != "",
                SuggestionModel.created_at >= since,
            )
            return int((await session.execute(stmt)).scalar_one())

    async def open(self, user_id: str, now: datetime) -> list[Suggestion]:
        """The offers that wait for an answer, newest first."""
        async with self._sessions() as session:
            stmt = (
                select(SuggestionModel)
                .where(
                    SuggestionModel.user_id == user_id,
                    SuggestionModel.state == SuggestionState.OPEN.value,
                    SuggestionModel.request_text != "",
                    SuggestionModel.expires_at > now,
                )
                .order_by(SuggestionModel.created_at.desc())
            )
            return [_view(row, now) for row in (await session.execute(stmt)).scalars()]

    async def get(self, user_id: str, suggestion_id: str, now: datetime) -> Suggestion | None:
        async with self._sessions() as session:
            row = await session.get(SuggestionModel, suggestion_id)
            return _view(row, now) if row is not None and row.user_id == user_id else None

    async def close(
        self,
        user_id: str,
        suggestion_id: str,
        state: SuggestionState,
        now: datetime,
        *,
        request_id: str | None = None,
    ) -> bool:
        """Move an OPEN suggestion on. One UPDATE decides, so of two answers at the same time one wins."""
        async with self._sessions() as session:
            result: Any = await session.execute(
                update(SuggestionModel)
                .where(
                    SuggestionModel.id == suggestion_id,
                    SuggestionModel.user_id == user_id,
                    SuggestionModel.state == SuggestionState.OPEN.value,
                    SuggestionModel.expires_at > now,
                )
                .values(state=state.value, request_id=request_id)
            )
            await session.commit()
            return bool(result.rowcount)

    async def withdraw(self, user_id: str, subject_id: str) -> None:
        async with self._sessions() as session:
            await session.execute(
                update(SuggestionModel)
                .where(
                    SuggestionModel.user_id == user_id,
                    SuggestionModel.subject_id == subject_id,
                    SuggestionModel.state == SuggestionState.OPEN.value,
                )
                .values(state=SuggestionState.WITHDRAWN.value)
            )
            await session.commit()

    async def last_answers(self, user_id: str, kind: SuggestionKind, limit: int) -> list[SuggestionState]:
        """The newest ``limit`` answered offers of a kind."""
        async with self._sessions() as session:
            stmt = (
                select(SuggestionModel.state)
                .where(
                    SuggestionModel.user_id == user_id,
                    SuggestionModel.kind == kind.value,
                    SuggestionModel.state.in_([SuggestionState.ACCEPTED.value, SuggestionState.DISMISSED.value]),
                )
                .order_by(SuggestionModel.created_at.desc())
                .limit(limit)
            )
            return [SuggestionState(state) for state in (await session.execute(stmt)).scalars()]

    async def settings(self, user_id: str) -> LevelSettings:
        async with self._sessions() as session:
            stmt = select(SuggestionLevelModel).where(SuggestionLevelModel.user_id == user_id)
            rows = {row.kind: row.level for row in (await session.execute(stmt)).scalars()}
        quiet = None
        if stored := rows.pop(_QUIET, None):
            start, _, end = stored.partition("-")
            quiet = QuietHours(start=int(start), end=int(end))
        levels = {kind: SuggestionLevel(rows.get(kind.value, SuggestionLevel.OFF.value)) for kind in SuggestionKind}
        return LevelSettings(levels=levels, quiet_hours=quiet)

    async def save(
        self,
        user_id: str,
        levels: dict[SuggestionKind, SuggestionLevel],
        *,
        quiet_hours: QuietHours | None = None,
        clear_quiet: bool = False,
        changed_by: ChangedBy,
        now: datetime,
    ) -> None:
        values = {kind.value: level.value for kind, level in levels.items()}
        if quiet_hours is not None:
            values[_QUIET] = f"{quiet_hours.start}-{quiet_hours.end}"
        async with self._sessions() as session:
            replaced = [*values, *([_QUIET] if clear_quiet else [])]
            await session.execute(
                delete(SuggestionLevelModel).where(
                    SuggestionLevelModel.user_id == user_id, SuggestionLevelModel.kind.in_(replaced)
                )
            )
            session.add_all(
                SuggestionLevelModel(
                    user_id=user_id, kind=kind, level=level, changed_by=changed_by.value, changed_at=now
                )
                for kind, level in values.items()
            )
            await session.commit()

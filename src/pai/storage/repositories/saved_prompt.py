"""Persistence of saved prompts. Every read and write names the owning user, so one user can never see or change
another's."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.storage.models import SavedPromptModel

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult


class SavedPromptLimitError(Exception):
    """The user already keeps the most saved prompts allowed."""


class SavedPromptRepository:
    """Saved prompts of one request's database session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: str) -> list[SavedPromptModel]:
        """The user's saved prompts, most recently used (or created) first."""
        stmt = select(SavedPromptModel).where(SavedPromptModel.user_id == user_id)
        rows = (await self._session.execute(stmt)).scalars().all()
        floor = datetime.min.replace(tzinfo=UTC)
        return sorted(rows, key=lambda r: r.last_used_at or r.created_at or floor, reverse=True)

    async def create(self, user_id: str, text: str, title: str, *, limit: int) -> SavedPromptModel:
        """Save a request; raises :class:`SavedPromptLimitError` when the user is at ``limit``."""
        count = (
            await self._session.execute(
                select(func.count()).select_from(SavedPromptModel).where(SavedPromptModel.user_id == user_id)
            )
        ).scalar_one()
        if count >= limit:
            raise SavedPromptLimitError(limit)
        row = SavedPromptModel(id=uuid4().hex, user_id=user_id, text=text, title=title, created_at=datetime.now(UTC))
        self._session.add(row)
        await self._session.flush()
        return row

    async def mark_used(self, user_id: str, prompt_id: str) -> SavedPromptModel | None:
        """Record that the user ran this prompt again; None when it is not theirs or does not exist."""
        row = await self._get(user_id, prompt_id)
        if row is not None:
            row.last_used_at = datetime.now(UTC)
            await self._session.flush()
        return row

    async def delete(self, user_id: str, prompt_id: str) -> bool:
        """Delete one of the user's prompts; False when it is not theirs or does not exist."""
        result = await self._session.execute(
            delete(SavedPromptModel).where(SavedPromptModel.id == prompt_id, SavedPromptModel.user_id == user_id)
        )
        return bool(cast("CursorResult[Any]", result).rowcount)

    async def _get(self, user_id: str, prompt_id: str) -> SavedPromptModel | None:
        stmt = select(SavedPromptModel).where(SavedPromptModel.id == prompt_id, SavedPromptModel.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

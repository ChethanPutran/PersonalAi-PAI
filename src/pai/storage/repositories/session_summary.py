"""Persistence of the per-session running summary (PAI-MEM-008). Every read and write names the owning user."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from pai.storage.models import ChatMessageModel, ChatSessionModel, SessionSummaryModel


@dataclass(frozen=True)
class SessionSummary:
    user_id: str
    session_id: str
    text: str
    covered_count: int
    covered_through: str | None
    tokens: int
    updated_at: datetime


def _view(row: SessionSummaryModel) -> SessionSummary:
    return SessionSummary(
        user_id=row.user_id,
        session_id=row.session_id,
        text=row.text,
        covered_count=row.covered_count,
        covered_through=row.covered_through,
        tokens=row.summary_tokens,
        updated_at=row.updated_at,
    )


class SessionSummaryRepository:
    def __init__(self, *, session_factory: Callable[[], Any]) -> None:
        self._factory = session_factory

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[Any]:
        async with self._factory() as s:
            yield s

    @staticmethod
    def _need_user(user_id: str | None) -> str:
        if not user_id:
            raise ValueError("session summaries are per user: user_id is required")
        return user_id

    async def get(self, user_id: str, session_id: str) -> SessionSummary | None:
        self._need_user(user_id)
        async with self._session() as s:
            row = (
                await s.execute(
                    select(SessionSummaryModel).where(
                        SessionSummaryModel.session_id == session_id, SessionSummaryModel.user_id == user_id
                    )
                )
            ).scalar_one_or_none()
            return _view(row) if row else None

    async def save(
        self,
        user_id: str,
        session_id: str,
        *,
        text: str,
        covered_count: int,
        covered_through: str | None,
        source_tokens: int,
        summary_tokens: int,
    ) -> bool:
        """Write the summary and the pointer in ONE transaction. False when the session is not the user's (or is gone), or
        holds fewer messages than the summary covers (some were removed by an edit while it was being written)."""
        self._need_user(user_id)
        async with self._session() as s:
            owner = (
                await s.execute(select(ChatSessionModel.user_id).where(ChatSessionModel.id == session_id))
            ).scalar_one_or_none()
            if owner != user_id:
                return False
            in_chat = select(func.count(ChatMessageModel.id)).where(ChatMessageModel.session_id == session_id)
            if (await s.execute(in_chat)).scalar_one() < covered_count:
                return False
            row = (
                await s.execute(select(SessionSummaryModel).where(SessionSummaryModel.session_id == session_id))
            ).scalar_one_or_none()
            if row is None:
                row = SessionSummaryModel(
                    session_id=session_id,
                    user_id=user_id,
                    text=text,
                    covered_count=covered_count,
                    covered_through=covered_through,
                    source_tokens=source_tokens,
                    summary_tokens=summary_tokens,
                    version=1,
                )
                s.add(row)
            else:
                row.text, row.covered_count, row.covered_through = text, covered_count, covered_through
                row.source_tokens, row.summary_tokens, row.version = source_tokens, summary_tokens, row.version + 1
                row.updated_at = datetime.now(UTC)
            await s.commit()
            return True

    async def delete(self, user_id: str, session_id: str) -> bool:
        self._need_user(user_id)
        async with self._session() as s:
            row = (
                await s.execute(
                    select(SessionSummaryModel).where(
                        SessionSummaryModel.session_id == session_id, SessionSummaryModel.user_id == user_id
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return False
            await s.delete(row)
            await s.commit()
            return True

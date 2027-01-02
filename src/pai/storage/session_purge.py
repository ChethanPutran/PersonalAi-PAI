"""Delete a chat session's rows from every table (PAI-API-009), and collect the ids its other traces hang on.

Like ``user_purge``: every mapped table with a ``session_id`` column is covered, so one added later is not forgotten.
Rows that name only a request or a task (attempts, notifications) go by the ids found first. Everything is limited to
the user: a session id is chosen by the client, so it proves nothing about who owns a row.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Table, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pai.storage.models import (
    AgentRunModel,
    ChatMessageModel,
    ChatSessionModel,
    DeletedSessionModel,
    NotificationModel,
    PlanModel,
    SkillRunModel,
    SuggestionModel,
    TaskAttemptModel,
    TaskModel,
)

_CHUNK = 400  # ids per IN (...), well under what SQLite and PostgreSQL accept


class SessionIds(BaseModel):
    """What the rest of the system calls the work of one chat."""

    requests: set[str] = Field(default_factory=set)
    tasks: set[str] = Field(default_factory=set)
    agents: set[str] = Field(default_factory=set)

    def merge(self, other: SessionIds) -> None:
        """Add the ids of ``other``."""
        self.requests |= other.requests
        self.tasks |= other.tasks
        self.agents |= other.agents


def session_tables() -> list[Table]:
    """The tables whose rows belong to a chat session, children before the tables they reference."""
    return [
        table
        for table in reversed(ChatSessionModel.metadata.sorted_tables)
        if "session_id" in table.c and table.name != DeletedSessionModel.__tablename__
    ]


def _chunks(ids: Iterable[str]) -> Iterator[list[str]]:
    ordered = sorted(ids)
    for start in range(0, len(ordered), _CHUNK):
        yield ordered[start : start + _CHUNK]


async def collect_ids(db: AsyncSession, user_id: str, session_id: str) -> SessionIds:
    """Request, task and agent ids of the user's session, from every table that knows one."""
    found = SessionIds()
    messages = select(ChatMessageModel.task_id, ChatMessageModel.metadata_json).join(
        ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id
    )
    for task_id, metadata in await db.execute(
        messages.where(ChatMessageModel.session_id == session_id, ChatSessionModel.user_id == user_id)
    ):
        found.tasks.add(task_id or "")
        found.requests.add(str((metadata or {}).get("request_id") or ""))
    plans = select(PlanModel.goal_id, PlanModel.extra).where(
        PlanModel.session_id == session_id, PlanModel.user_id == user_id
    )
    for goal_id, extra in await db.execute(plans):
        found.requests |= {goal_id or "", str((extra or {}).get("request_id") or "")}
    for model, column, into in (
        (SkillRunModel, SkillRunModel.request_id, found.requests),
        (TaskModel, TaskModel.id, found.tasks),
        (AgentRunModel, AgentRunModel.id, found.agents),
    ):
        rows = await db.execute(select(column).where(model.session_id == session_id, model.user_id == user_id))
        into.update(rows.scalars())
    for chunk in _chunks(found.tasks):
        rows = await db.execute(
            select(TaskAttemptModel.request_id).where(
                TaskAttemptModel.task_id.in_(chunk), TaskAttemptModel.user_id == user_id
            )
        )
        found.requests.update(rows.scalars())
    found.requests.discard("")
    found.tasks.discard("")
    return found


async def purge_session_rows(db: AsyncSession, user_id: str, session_id: str, ids: SessionIds) -> int:
    """Delete the rows of the session and of its requests, tasks and agents; the caller commits. Returns rows deleted.

    Rows without a ``user_id`` column (messages) go only when the session itself is the user's."""
    owner = await db.scalar(select(ChatSessionModel.user_id).where(ChatSessionModel.id == session_id))
    removed = 0

    async def drop(table: Any, *where: ColumnElement[bool]) -> None:
        nonlocal removed
        result = await db.execute(delete(table).where(*where))
        removed += int(getattr(result, "rowcount", 0) or 0)

    for table in session_tables():
        if "user_id" in table.c:
            await drop(table, table.c.session_id == session_id, table.c.user_id == user_id)
        elif owner == user_id:
            await drop(table, table.c.session_id == session_id)
    for chunk in _chunks(ids.requests):
        await drop(TaskAttemptModel, TaskAttemptModel.request_id.in_(chunk), TaskAttemptModel.user_id == user_id)
        await drop(NotificationModel, NotificationModel.request_id.in_(chunk), NotificationModel.user_id == user_id)
        # an offer keeps a job or device name, never chat text: only its link to the request goes
        await db.execute(
            update(SuggestionModel)
            .where(SuggestionModel.request_id.in_(chunk), SuggestionModel.user_id == user_id)
            .values(request_id=None)
        )
    for chunk in _chunks(ids.tasks | ids.agents):
        await drop(TaskModel, TaskModel.id.in_(chunk), TaskModel.user_id == user_id)
        await drop(TaskAttemptModel, TaskAttemptModel.task_id.in_(chunk), TaskAttemptModel.user_id == user_id)
        about = or_(NotificationModel.task_id.in_(chunk), NotificationModel.subject_id.in_(chunk))
        await drop(NotificationModel, about, NotificationModel.user_id == user_id)
    await drop(ChatSessionModel, ChatSessionModel.id == session_id, ChatSessionModel.user_id == user_id)
    return removed

"""DB-backed task store — same interface as pai.tasks.store.TaskStore."""

from __future__ import annotations

import builtins
import logging
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.storage.models import TaskModel
from pai.tasks.models import Task, TaskStatus, TaskType
from pai.tasks.store import FINAL_STORED_STATUSES, DuplicateIdempotencyKey, StaleTaskWrite, TaskNotFoundError

logger = logging.getLogger(__name__)


_TASK_TYPES = {t.value for t in TaskType}


def upgrade_legacy_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Bring a stored task written by an older schema up to the current Task shape.

    Older versions stored: ``title`` (now ``name``); ``type`` as a free-form action name
    ("create_reminder") rather than a TaskType; and a ``result`` without ``task_id``.
    Nothing is deleted: the old action name is kept as the capability (if none) and in
    ``metadata.legacy_type``. Current-format payloads pass through unchanged.
    """
    data = dict(payload)
    if not data.get("name"):
        data["name"] = data.get("title") or data.get("capability") or data.get("type") or str(data.get("id", "task"))
    if data.get("type") not in _TASK_TYPES:
        legacy = data.get("type")
        data["type"] = TaskType.ONE_SHOT.value
        if legacy:
            data["metadata"] = {**(data.get("metadata") or {}), "legacy_type": legacy}
            data.setdefault("capability", None)
            if not data.get("capability"):
                data["capability"] = legacy
    result = data.get("result")
    if isinstance(result, dict) and "task_id" not in result:
        data["result"] = {**result, "task_id": data.get("id", "")}
    return data


class TaskRepository:
    """Persistent Task store. Async, session-per-call.

    Every write opens its own session + commit — no long-held sessions,
    so the manager can call from arbitrary coroutines without holding
    up the pool. If you later move to a unit-of-work per request, swap
    the session_factory for a caller-scoped one.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.session_factory = session_factory

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def create(self, task: Task) -> Task:
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            existing = await session.get(TaskModel, task.id)
            if existing is not None:
                raise ValueError(f"Task already exists: {task.id}")

            session.add(
                TaskModel(
                    id=task.id,
                    status=task.status.value,
                    user_id=task.user_id,
                    session_id=task.session_id,
                    parent_task_id=task.parent_task_id,
                    created_at=task.created_at,
                    payload=task.to_dict(),
                    idempotency_key=task.idempotency_key or None,
                    updated_at=now,
                )
            )
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                if task.idempotency_key and await session.scalar(
                    select(TaskModel.id).where(TaskModel.idempotency_key == task.idempotency_key)
                ):
                    raise DuplicateIdempotencyKey(task.idempotency_key) from exc
                raise
        return task

    async def save(self, task: Task) -> Task:
        """Write the task, unless that would move it out of a final state another writer already stored.

        One conditional UPDATE (not read-then-write), so a ``cancel()`` committed between this caller's read and
        its save cannot be undone by the stale copy: ``StaleTaskWrite`` instead. Writing the same final status
        again, and every non-final transition, are unaffected.
        """
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            result = await session.execute(
                update(TaskModel)
                .where(
                    TaskModel.id == task.id,
                    or_(TaskModel.status == task.status.value, TaskModel.status.notin_(FINAL_STORED_STATUSES)),
                )
                .values(
                    status=task.status.value,
                    user_id=task.user_id,
                    session_id=task.session_id,
                    parent_task_id=task.parent_task_id,
                    payload=task.to_dict(),
                    updated_at=now,
                )
            )
            if cast("CursorResult[Any]", result).rowcount == 0:
                await session.rollback()
                if await session.get(TaskModel, task.id) is None:
                    raise TaskNotFoundError(task.id)
                raise StaleTaskWrite(task.id)
            await session.commit()
        return task

    async def upsert(self, task: Task) -> Task:
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            row = await session.get(TaskModel, task.id)
            if row is None:
                session.add(
                    TaskModel(
                        id=task.id,
                        status=task.status.value,
                        user_id=task.user_id,
                        session_id=task.session_id,
                        parent_task_id=task.parent_task_id,
                        created_at=task.created_at,
                        payload=task.to_dict(),
                        idempotency_key=task.idempotency_key or None,
                        updated_at=now,
                    )
                )
            else:
                row.status = task.status.value
                row.user_id = task.user_id
                row.session_id = task.session_id
                row.parent_task_id = task.parent_task_id
                row.payload = task.to_dict()
                row.updated_at = now

            await session.commit()
        return task

    async def delete(self, task_id: str) -> bool:
        async with self.session_factory() as session:
            result = await session.execute(
                delete(TaskModel).where(TaskModel.id == task_id),
            )
            await session.commit()
            return cast("CursorResult[Any]", result).rowcount > 0

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get(self, task_id: str) -> Task | None:
        async with self.session_factory() as session:
            row = await session.get(TaskModel, task_id)
            if row is None:
                return None
            return self._row_to_task(row)

    async def require(self, task_id: str) -> Task:
        task = await self.get(task_id)
        if task is None:
            raise TaskNotFoundError(task_id)
        return task

    async def get_by_idempotency_key(
        self,
        key: str,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
    ) -> Task | None:
        """The task stored under ``key`` (one indexed lookup: the column is UNIQUE), optionally only if it is this
        user's / session's."""
        if not key:
            return None
        async with self.session_factory() as session:
            stmt = select(TaskModel).where(TaskModel.idempotency_key == key)
            if user_id is not None:
                stmt = stmt.where(TaskModel.user_id == user_id)
            if session_id is not None:
                stmt = stmt.where(TaskModel.session_id == session_id)
            row = (await session.execute(stmt)).scalars().first()
            return self._row_to_task(row) if row is not None else None

    async def list(
        self,
        *,
        status: TaskStatus | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        limit: int | None = None,
    ) -> builtins.list[Task]:
        async with self.session_factory() as session:
            stmt = select(TaskModel).order_by(TaskModel.created_at.desc())
            if status is not None:
                stmt = stmt.where(TaskModel.status == status.value)
            if user_id is not None:
                stmt = stmt.where(TaskModel.user_id == user_id)
            if session_id is not None:
                stmt = stmt.where(TaskModel.session_id == session_id)
            if limit is not None:
                stmt = stmt.limit(limit)

            rows = (await session.execute(stmt)).scalars().all()
            tasks: list[Task] = []
            for r in rows:
                try:
                    tasks.append(self._row_to_task(r))
                except Exception as exc:  # noqa: BLE001 - one bad row must not break the list
                    # One unreadable row must not take the whole task list down with it.
                    logger.warning(
                        "TaskRepository: skipping unreadable task row %s: %s",
                        r.id,
                        str(exc).splitlines()[0] if str(exc) else type(exc).__name__,
                    )
            return tasks

    async def count(
        self,
        *,
        status: TaskStatus | None = None,
    ) -> int:
        async with self.session_factory() as session:
            stmt = select(func.count()).select_from(TaskModel)
            if status is not None:
                stmt = stmt.where(TaskModel.status == status.value)
            return (await session.execute(stmt)).scalar_one()

    async def clear(self) -> None:
        """Wipe all tasks — tests only."""
        async with self.session_factory() as session:
            await session.execute(delete(TaskModel))
            await session.commit()

    # ------------------------------------------------------------------
    # Row <-> Task
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_task(row: TaskModel) -> Task:
        # Pydantic parses strings/enums/result dict back into types.
        return Task(**upgrade_legacy_payload(row.payload))

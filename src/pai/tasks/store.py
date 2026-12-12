from __future__ import annotations

import asyncio
from typing import Dict, List, Optional, Protocol

from pai.tasks.models import Task, TaskStatus


class TaskNotFoundError(KeyError):
    """Raised when a task does not exist."""


class StaleTaskWrite(Exception):
    """A save from an out-of-date copy would have moved a task out of a state that is final in the store.

    ``COMPLETED`` and ``CANCELLED`` are final (``tasks/lifecycle.py``). A late result from a copy read before a
    ``cancel()`` must not turn the user's cancel back into "completed"; the caller keeps what the store says.
    """


class DuplicateIdempotencyKey(Exception):
    """A task with this idempotency key is already stored (a unique column in the database).

    The in-process claim in ``TaskManager.run`` normally prevents it; this is the last guard when two workers or a
    restart race. The caller finds the stored task and joins it instead of running the step twice.
    """

    def __init__(self, key: str) -> None:
        super().__init__(f"idempotency key already used: {key}")
        self.key = key


FINAL_STORED_STATUSES = ("completed", "cancelled")

class TaskStoreProtocol(Protocol):
    async def create(self, task: Task) -> Task: ...
    async def save(self, task: Task) -> Task: ...
    async def upsert(self, task: Task) -> Task: ...
    async def get(self, task_id: str) -> Optional[Task]: ...
    async def require(self, task_id: str) -> Task: ...
    async def delete(self, task_id: str) -> bool: ...
    async def list(
        self,
        *,
        status: Optional[TaskStatus] = None,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Task]: ...
    async def get_by_idempotency_key(
        self, key: str, *, user_id: Optional[str] = None, session_id: Optional[str] = None,
    ) -> Optional[Task]: ...
    async def count(
        self,
        *, status: Optional[TaskStatus] = None,
    ) -> int: ...
    async def clear(self) -> None: ...

class TaskStore:
    """
    Async in-memory task store.

    This is the runtime task store.

    Persistent storage can later be implemented behind the same interface
    using pai.storage.repositories.
    """

    def __init__(self, max_history: int = 1000) -> None:
        self._tasks: Dict[str, Task] = {}
        self._lock = asyncio.Lock()
        self.max_history = max_history

    def _evict_terminal(self) -> None:
        """Keep at most ``max_history`` finished tasks (oldest go first); never touches live ones."""
        finished = [t for t in self._tasks.values() if t.terminal]
        excess = len(finished) - self.max_history
        if excess > 0:
            finished.sort(key=lambda t: t.completed_at or t.created_at)
            for t in finished[:excess]:
                del self._tasks[t.id]

    async def create(self, task: Task) -> Task:
        async with self._lock:
            if task.id in self._tasks:
                raise ValueError(
                    f"Task already exists: {task.id}"
                )
            if task.idempotency_key and any(t.idempotency_key == task.idempotency_key for t in self._tasks.values()):
                raise DuplicateIdempotencyKey(task.idempotency_key)

            self._tasks[task.id] = task
            self._evict_terminal()
            return task

    async def save(self, task: Task) -> Task:
        async with self._lock:
            current = self._tasks.get(task.id)
            if current is None:
                raise TaskNotFoundError(task.id)
            if (current is not task and current.status.value in FINAL_STORED_STATUSES
                    and task.status != current.status):
                raise StaleTaskWrite(task.id)

            self._tasks[task.id] = task
            self._evict_terminal()
            return task

    async def upsert(self, task: Task) -> Task:
        async with self._lock:
            self._tasks[task.id] = task
            return task

    async def get(self, task_id: str) -> Optional[Task]:
        async with self._lock:
            return self._tasks.get(task_id)

    async def require(self, task_id: str) -> Task:
        task = await self.get(task_id)

        if task is None:
            raise TaskNotFoundError(task_id)

        return task

    async def delete(self, task_id: str) -> bool:
        async with self._lock:
            return self._tasks.pop(task_id, None) is not None

    async def get_by_idempotency_key(
        self, key: str, *, user_id: Optional[str] = None, session_id: Optional[str] = None,
    ) -> Optional[Task]:
        async with self._lock:
            for task in self._tasks.values():
                if (task.idempotency_key == key and (user_id is None or task.user_id == user_id)
                        and (session_id is None or task.session_id == session_id)):
                    return task
        return None

    async def list(
        self,
        *,
        status: Optional[TaskStatus] = None,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Task]:
        async with self._lock:
            tasks = list(self._tasks.values())

        if status is not None:
            tasks = [
                task
                for task in tasks
                if task.status == status
            ]

        if user_id is not None:
            tasks = [
                task
                for task in tasks
                if task.user_id == user_id
            ]

        if session_id is not None:
            tasks = [
                task
                for task in tasks
                if task.session_id == session_id
            ]

        tasks.sort(
            key=lambda task: task.created_at,
            reverse=True,
        )

        if limit is not None:
            tasks = tasks[:limit]

        return tasks

    async def count(
        self,
        *,
        status: Optional[TaskStatus] = None,
    ) -> int:
        tasks = await self.list(status=status)
        return len(tasks)

    async def clear(self) -> None:
        async with self._lock:
            self._tasks.clear()

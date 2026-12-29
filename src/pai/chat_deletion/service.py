"""ChatDeletionService: delete a chat, then everything else that exists because of it, until nothing is left.

``delete`` ends what the chat is still running, removes its rows in one transaction and leaves a ``deleted_sessions``
row (ids only). From then on the chat is gone for the user and nothing new is written for it. The other places are
then purged by the :data:`Step` list (``steps.py``). Each step can be repeated, and is: work that was in flight can
still write a last trace line, and a store can be down. The background loop runs the steps again until a run after the
settling time succeeds in every one, also after a restart.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.storage.models import ChatSessionModel, DeletedSessionModel
from pai.storage.session_purge import SessionIds, collect_ids, purge_session_rows

CHECK_EVERY_SECONDS = 30.0
#: Work that was running when the chat was deleted gets this long to write its last lines before the final purge.
SETTLE = timedelta(minutes=2)
#: The request answers after this long at most; the purge goes on in the background.
ANSWER_WITHIN_SECONDS = 10.0
MAX_BACKOFF = timedelta(hours=1)


@dataclass(frozen=True)
class DeletedChat:
    """The chat to purge."""

    user_id: str
    session_id: str
    ids: SessionIds = field(default_factory=SessionIds)


#: Purge one place; raises when it could not. Must be repeatable.
Step = tuple[str, Callable[[DeletedChat], Awaitable[object]]]


class ChatDeletionService:
    """See the module docstring."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        steps: list[Step],
        stop: Callable[[str, str], Awaitable[None]],
        is_running: Callable[[str, str], bool],
        refuse_writes: Callable[[list[str]], None],
    ) -> None:
        self._sessions = session_factory
        self._steps = steps
        self._stop = stop
        self._is_running = is_running
        self._refuse_writes = refuse_writes
        self._purges: set[asyncio.Task[None]] = set()
        self._loop_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()  # one purge at a time: the steps rewrite shared files

    async def start(self) -> None:
        """Refuse writes for every chat deleted before, and go on with purges that are not complete."""
        async with self._sessions() as db:
            self._refuse_writes(list((await db.execute(select(DeletedSessionModel.session_id))).scalars()))
        self._loop_task = asyncio.create_task(self._loop(), name="chat-deletion")

    async def shutdown(self) -> None:
        """Stop; an unfinished purge goes on after the next start."""
        tasks = [t for t in (self._loop_task, *self._purges) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._loop_task = None

    async def delete(self, user_id: str, session_id: str) -> bool:
        """Delete the user's chat. ``False`` when they have no such chat (nothing is touched)."""
        async with self._sessions() as db:
            owner = await db.scalar(select(ChatSessionModel.user_id).where(ChatSessionModel.id == session_id))
        if owner != user_id:
            return False
        self._refuse_writes([session_id])
        await self._end_work(user_id, session_id)
        async with self._sessions.begin() as db:
            if await db.get(DeletedSessionModel, session_id) is None:
                db.add(DeletedSessionModel(session_id=session_id, user_id=user_id, next_attempt_at=datetime.now(UTC)))
                await db.flush()
            ids = await collect_ids(db, user_id, session_id)
            await self._remember(db, session_id, ids)
            await purge_session_rows(db, user_id, session_id, ids)
        purge = asyncio.create_task(self.purge(session_id), name=f"chat-purge:{session_id}")
        self._purges.add(purge)
        purge.add_done_callback(self._purges.discard)
        await asyncio.wait({purge}, timeout=ANSWER_WITHIN_SECONDS)
        return True

    async def _end_work(self, user_id: str, session_id: str) -> None:
        try:
            await self._stop(user_id, session_id)
        except Exception as exc:  # noqa: BLE001 - boundary: work that will not stop must not keep the chat alive
            logger.warning("chat deletion: could not stop the work of {}: {}", session_id, exc)

    @staticmethod
    async def _remember(db: AsyncSession, session_id: str, ids: SessionIds) -> SessionIds:
        """Add ``ids`` to the deletion's row: the rows they were read from are about to go."""
        row = await db.get_one(DeletedSessionModel, session_id)
        known = SessionIds.model_validate(row.ids or {})
        known.merge(ids)
        row.ids = known.model_dump(mode="json")
        return known

    async def purge(self, session_id: str) -> None:
        """Run every step for a deleted chat once and note when to run them again (never, once complete)."""
        async with self._lock:
            async with self._sessions() as db:
                row = await db.get(DeletedSessionModel, session_id)
                if row is None:  # the account was deleted meanwhile
                    return
                user_id, deleted_at = row.user_id, _aware(row.deleted_at)
            settled = datetime.now(UTC) - deleted_at >= SETTLE and not self._is_running(user_id, session_id)
            failed = await self._run_steps(user_id, session_id)
            async with self._sessions.begin() as db:
                row = await db.get(DeletedSessionModel, session_id)
                if row is None:
                    return
                row.attempts += 1
                now = datetime.now(UTC)
                if failed:
                    row.next_attempt_at = now + min(MAX_BACKOFF, SETTLE * 2 ** min(row.attempts, 10))
                else:
                    row.next_attempt_at = None if settled else now + SETTLE
            if failed:
                logger.warning("chat deletion: {} is not complete, will retry: {}", session_id, ", ".join(failed))

    async def _run_steps(self, user_id: str, session_id: str) -> list[str]:
        """The names of the steps that failed."""
        await self._end_work(user_id, session_id)
        async with self._sessions.begin() as db:  # rows a request in flight wrote since
            ids = await self._remember(db, session_id, await collect_ids(db, user_id, session_id))
            await purge_session_rows(db, user_id, session_id, ids)
        chat = DeletedChat(user_id=user_id, session_id=session_id, ids=ids)
        failed: list[str] = []
        for name, step in self._steps:
            try:
                await step(chat)
            except Exception as exc:  # noqa: BLE001 - boundary: one place that fails must not keep the others
                logger.warning("chat deletion: {} failed: {}: {}", name, type(exc).__name__, exc)
                failed.append(name)
        return failed

    async def run_due(self) -> int:
        """Purge every deleted chat whose next attempt is due. Returns how many."""
        async with self._sessions() as db:
            due = list(
                (
                    await db.execute(
                        select(DeletedSessionModel.session_id).where(
                            DeletedSessionModel.next_attempt_at <= datetime.now(UTC)
                        )
                    )
                ).scalars()
            )
        for session_id in due:
            await self.purge(session_id)
        return len(due)

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_due()
            except Exception as exc:  # noqa: BLE001 - boundary: the loop must survive a bad round
                logger.warning("chat deletion: round failed: {}", exc)
            await asyncio.sleep(CHECK_EVERY_SECONDS)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)  # SQLite returns it without a zone

"""The user's to-dos in the database, together with their reminders.

A reminder is an ordinary one-time schedule. It is written in the same transaction as its item, so ticking off, deleting
or moving an item can never leave a reminder behind or lose one.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.ref_match import AmbiguousRef, norm, resolve_ref
from pai.scheduler.validation import DEVICE_EXECUTOR, REMINDER_CAPABILITY
from pai.storage.models import ScheduleModel, TodoModel, UserModel
from pai.todo.due import Due
from pai.todo.models import (
    DEFAULT_LIST,
    MAX_LIST_NAME,
    MAX_NOTE,
    MAX_OPEN,
    MAX_TITLE,
    DueFilter,
    TodoChange,
    TodoDraft,
    TodoError,
    TodoItem,
    TodoNotFoundError,
    TodoPage,
)

_LIST_WORD = " list"
_NAMES_SHOWN = 5


def _utc(moment: datetime) -> datetime:
    """SQLite gives times back without their zone; they were stored in UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _line(text: str, name: str, limit: int) -> str:
    """One line of text, not empty and not too long."""
    line = " ".join(text.split())
    if not line:
        raise TodoError(f"A to-do needs a {name}.")
    if len(line) > limit:
        raise TodoError(f"The {name} is too long (limit {limit} characters).")
    return line


def _note(text: str) -> str:
    if len(text.strip()) > MAX_NOTE:
        raise TodoError(f"The note is too long (limit {MAX_NOTE} characters).")
    return text.strip()


def _list_key(name: str) -> str:
    """ "Shopping", "shopping list" and "SHOPPING" are one list."""
    return norm(name).removesuffix(_LIST_WORD)


class TodoStore:
    """Every method takes the owner's id and only ever sees that user's items."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        default_timezone: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._default_zone = ZoneInfo(default_timezone)
        self._now = now

    async def add(self, user_id: str, drafts: list[TodoDraft]) -> list[TodoItem]:
        """Add all of ``drafts``, or none when one is refused."""
        async with self._sessions() as session:
            open_now = await session.scalar(
                select(func.count())
                .select_from(TodoModel)
                .where(TodoModel.user_id == user_id, TodoModel.done_at.is_(None))
            )
            if (open_now or 0) + len(drafts) > MAX_OPEN:
                raise TodoError(f"You can have at most {MAX_OPEN} open to-dos. Tick some off first.")
            zone = await self._zone(session, user_id)
            names = await self._list_names(session, user_id)
            rows = []
            for draft in drafts:
                row = TodoModel(id=uuid.uuid4().hex[:16], user_id=user_id, created_at=self._now())
                row.title, row.note = _line(draft.title, "title", MAX_TITLE), _note(draft.note)
                row.list_name = self._list_name(draft.list, names)
                names.append(row.list_name)
                self._set_due(row, draft.due, zone)
                await self._set_reminder(session, row, zone, wanted=draft.remind)
                session.add(row)
                rows.append(row)
            await session.commit()
            return await self._items(session, rows, zone)

    async def page(
        self,
        user_id: str,
        *,
        list_name: str = "",
        due: DueFilter = DueFilter.ANY,
        done: bool = False,
        limit: int = 50,
    ) -> TodoPage:
        """Open items, the soonest due first; or the done ones, the newest first."""
        async with self._sessions() as session:
            zone = await self._zone(session, user_id)
            now = self._now().astimezone(zone)
            names = await self._list_names(session, user_id)
            rows = [
                row
                for row in await self._rows(session, user_id, done=done)
                if not list_name or _list_key(row.list_name) == _list_key(list_name)
            ]
            if due is not DueFilter.ANY:
                rows = [row for row in rows if (d := self._due(row, zone)) and d.matches(due, now)]
            return TodoPage(items=await self._items(session, rows[:limit], zone), count=len(rows), lists=names)

    async def change(self, user_id: str, ref: str, change: TodoChange, *, by_id: bool = False) -> TodoItem:
        """Change the item with this id or title. Ticking off removes its reminder; a new due date moves it."""
        given = change.model_fields_set
        if not given:
            raise TodoError("Nothing to change.")
        async with self._sessions() as session:
            row = await self._find(session, user_id, ref, by_id=by_id, prefer_done=change.done is False)
            zone = await self._zone(session, user_id)
            had_reminder = await self._live_reminders(session, [row]) != set()
            if change.title is not None:
                row.title = _line(change.title, "title", MAX_TITLE)
            if change.note is not None:
                row.note = _note(change.note)
            if change.list is not None:
                row.list_name = self._list_name(change.list, await self._list_names(session, user_id))
            if "due" in given:
                self._set_due(row, change.due, zone)
            if change.done is not None and change.done != (row.done_at is not None):
                row.done_at = self._now() if change.done else None
            asked = change.remind is True
            keeps = had_reminder and change.remind is not False and row.done_at is None
            await self._set_reminder(session, row, zone, wanted=asked or keeps, insist=asked)
            await session.commit()
            return (await self._items(session, [row], zone))[0]

    async def remove(self, user_id: str, ref: str, *, by_id: bool = False) -> TodoItem:
        """Delete an item and its reminder for good. The title must be the whole title."""
        async with self._sessions() as session:
            row = await self._find(session, user_id, ref, by_id=by_id, exact=True)
            zone = await self._zone(session, user_id)
            item = (await self._items(session, [row], zone))[0]
            await self._set_reminder(session, row, zone, wanted=False)
            await session.delete(row)
            await session.commit()
            return item

    # ---- reading ----

    async def _zone(self, session: AsyncSession, user_id: str) -> ZoneInfo:
        name = await session.scalar(select(UserModel.timezone).where(UserModel.id == user_id))
        try:
            return ZoneInfo(name) if name else self._default_zone
        except (ZoneInfoNotFoundError, ValueError):
            return self._default_zone

    @staticmethod
    async def _rows(session: AsyncSession, user_id: str, *, done: bool) -> list[TodoModel]:
        query = select(TodoModel).where(TodoModel.user_id == user_id)
        if done:
            query = query.where(TodoModel.done_at.is_not(None)).order_by(TodoModel.done_at.desc()).limit(MAX_OPEN)
            return list(await session.scalars(query))
        rows = await session.scalars(query.where(TodoModel.done_at.is_(None)).order_by(TodoModel.created_at))
        far = datetime.max.date()
        # A day without a time goes after that day's times: it is due by the end of the day.
        return sorted(
            rows,
            key=lambda r: (r.due_on or far, _utc(r.due_at).timestamp() if r.due_at else float("inf")),
        )

    async def _find(
        self,
        session: AsyncSession,
        user_id: str,
        ref: str,
        *,
        by_id: bool,
        exact: bool = False,
        prefer_done: bool = False,
    ) -> TodoModel:
        """The item with this id; else the one with this title; else (unless ``exact``) the one title holding all these
        words, so "milk" finds "Buy milk". Open items come before done ones, as the user means those."""
        by_key = await session.get(TodoModel, ref)
        if by_key is not None and by_key.user_id == user_id:
            return by_key
        if not by_id:
            for done in (prefer_done, not prefer_done):
                rows = await self._rows(session, user_id, done=done)
                try:
                    hit = resolve_ref(ref, rows, id_of=lambda r: r.id, name_of=lambda r: r.title, noun="to-do")
                except AmbiguousRef as exc:
                    raise TodoError(str(exc)) from exc
                if hit is None and not exact:
                    hit = self._by_words(ref, rows)
                if hit is not None:
                    return hit
        raise TodoNotFoundError("To-do not found.")

    @staticmethod
    def _by_words(ref: str, rows: Iterable[TodoModel]) -> TodoModel | None:
        words = set(norm(ref).split())
        hits = [row for row in rows if words and words <= set(norm(row.title).split())]
        if len(hits) > 1:
            names = ", ".join(f"{row.title} ({row.id})" for row in hits[:_NAMES_SHOWN])
            raise TodoError(f"More than one to-do has '{ref}' in it: {names}. Which one?")
        return hits[0] if hits else None

    @staticmethod
    async def _list_names(session: AsyncSession, user_id: str) -> list[str]:
        query = select(TodoModel.list_name).where(TodoModel.user_id == user_id, TodoModel.done_at.is_(None))
        return sorted(await session.scalars(query.distinct()))

    @staticmethod
    def _list_name(name: str, existing: Iterable[str]) -> str:
        """The list the user means: one they have under another spelling, else a new one."""
        name = _line(name, "list name", MAX_LIST_NAME)
        return next((known for known in [DEFAULT_LIST, *existing] if _list_key(known) == _list_key(name)), name)

    @staticmethod
    def _due(row: TodoModel, zone: ZoneInfo) -> Due | None:
        if row.due_at is not None:
            return Due.of(_utc(row.due_at), zone)
        return Due(row.due_on) if row.due_on else None

    async def _items(self, session: AsyncSession, rows: list[TodoModel], zone: ZoneInfo) -> list[TodoItem]:
        now = self._now().astimezone(zone)
        live = await self._live_reminders(session, rows)
        items = []
        for row in rows:
            due = self._due(row, zone)
            done = row.done_at is not None
            items.append(
                TodoItem(
                    id=row.id,
                    title=row.title,
                    note=row.note,
                    list=row.list_name,
                    due=due.text() if due else None,
                    overdue=due is not None and not done and due.overdue(now),
                    remind=row.schedule_id in live,
                    done=done,
                    created_at=_utc(row.created_at),
                    done_at=_utc(row.done_at) if row.done_at else None,
                )
            )
        return items

    # ---- writing ----

    @staticmethod
    def _set_due(row: TodoModel, text: str | None, zone: ZoneInfo) -> None:
        due = Due.parse(text, zone) if text and text.strip() else None
        row.due_on = due.day if due else None
        row.due_at = due.at.astimezone(UTC) if due and due.at else None

    @staticmethod
    async def _live_reminders(session: AsyncSession, rows: Iterable[TodoModel]) -> set[str]:
        """The reminders of ``rows`` that will still go off: the user may have deleted one in Reminders."""
        ids = [row.schedule_id for row in rows if row.schedule_id]
        if not ids:
            return set()
        query = select(ScheduleModel.id).where(ScheduleModel.id.in_(ids), ScheduleModel.enabled.is_(True))
        return set(await session.scalars(query))

    async def _set_reminder(
        self, session: AsyncSession, row: TodoModel, zone: ZoneInfo, *, wanted: bool, insist: bool = True
    ) -> None:
        """Replace the item's reminder. Without ``insist`` one that no longer makes sense is dropped quietly."""
        if row.schedule_id:
            await session.execute(
                delete(ScheduleModel).where(ScheduleModel.id == row.schedule_id, ScheduleModel.user_id == row.user_id)
            )
            row.schedule_id = None
        if not wanted:
            return
        due = self._due(row, zone)
        when = due.reminder_time(zone) if due else None
        if when is None or when <= self._now() or row.done_at is not None:
            if not insist:
                return
            if row.done_at is not None:
                raise TodoError("This to-do is done. Reopen it to be reminded.")
            raise TodoError(
                "That time has already passed, so there is nothing to remind you of."
                if when
                else "A reminder needs a due date."
            )
        reminder = ScheduleModel(
            id=str(uuid.uuid4()),
            user_id=row.user_id,
            title=row.title,
            body=row.note,
            kind="one_shot",
            timezone=zone.key,
            capability=REMINDER_CAPABILITY,
            parameters={"title": row.title, "body": row.note},
            executor=DEVICE_EXECUTOR,
            enabled=True,
            fire_at=when,
            next_fire_at=when,
        )
        session.add(reminder)
        row.schedule_id = reminder.id

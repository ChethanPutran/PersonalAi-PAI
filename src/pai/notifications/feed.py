"""The per-user notification feed behind the app's bell (``GET /notifications``; design PAI-COM-011).

The server records short, plain entries from events it already publishes (an approval waiting, an acting request
that finished or failed, a device that went offline or came back, a watch, an agent, a transfer, a plugin install that
failed). Entries are per user, kept ``notification_feed.retention_days`` and at most ``max_per_user``, and carry a
read time. Every new entry is also pushed to the owner's connected devices as ``{"type": "notification", ...}``.

Only text the server wrote itself (titles from the plan, device names, fixed phrases) is stored; tool output and
model text never are.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from uuid import uuid4

from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pai.config.models.notification_feed import NotificationFeedConfig
from pai.storage.models import NotificationModel

PUSH_FRAME_TYPE = "notification"
MAX_TITLE_CHARS = 200
MAX_BODY_CHARS = 400
MAX_PAGE = 100
MAX_READ_IDS = 500


class NotificationKind(StrEnum):
    """What happened."""

    APPROVAL_NEEDED = "approval_needed"
    REQUEST_FINISHED = "request_finished"
    REQUEST_FAILED = "request_failed"
    DEVICE_OFFLINE = "device_offline"
    DEVICE_ONLINE = "device_online"
    WATCH = "watch"
    AGENT = "agent"
    TRANSFER = "transfer"
    SCHEDULE = "schedule"  # a scheduled skill ended
    PLUGIN_FAILED = "plugin_failed"
    INTEGRATION = "integration"  # a connected service needs the user to connect it again
    ALERT = "alert"  # an admin alert fired or cleared (admins only; pai.alerts)
    REGISTRATION = "registration"  # an account waits for approval (admins only; pai.security.registration)
    SUGGESTION = "suggestion"  # something happened that the user may want to act on (pai.suggestions)


REQUEST_KINDS = (NotificationKind.REQUEST_FINISHED, NotificationKind.REQUEST_FAILED)


class NotificationLevel(StrEnum):
    """How the app shows it: plain, needs the person, or went wrong."""

    INFO = "info"
    ATTENTION = "attention"
    ERROR = "error"


class SubjectType(StrEnum):
    """What the entry is about, so the app can open it."""

    TASK = "task"
    REQUEST = "request"
    DEVICE = "device"
    WATCH = "watch"
    AGENT = "agent"
    TRANSFER = "transfer"
    SCHEDULE = "schedule"
    PLUGIN_OPERATION = "plugin_operation"
    INTEGRATION = "integration"
    ALERT = "alert"
    USER = "user"


class NewNotification(BaseModel):
    """An entry to record."""

    user_id: str
    kind: NotificationKind
    level: NotificationLevel = NotificationLevel.INFO
    title: str
    body: str = ""
    subject_type: SubjectType | None = None
    subject_id: str | None = None
    request_id: str | None = None
    task_id: str | None = None
    device_id: str | None = None


class NotificationView(BaseModel):
    """One entry as clients see it."""

    id: str
    kind: NotificationKind
    level: NotificationLevel
    title: str
    body: str
    subject_type: SubjectType | None = None
    subject_id: str | None = None
    request_id: str | None = None
    task_id: str | None = None
    device_id: str | None = None
    created_at: datetime
    read: bool


class NotificationPage(BaseModel):
    """A page of the feed, newest first; ``next_before`` asks for the next (older) page."""

    items: list[NotificationView]
    unread: int
    next_before: datetime | None = None


class MarkReadIn(BaseModel):
    """Mark some entries read (``ids``) or every entry (``all``)."""

    ids: list[str] = Field(default_factory=list, max_length=MAX_READ_IDS)
    all: bool = False


class MarkReadOut(BaseModel):
    updated: int
    unread: int


class DeviceSender(Protocol):
    """The part of the device manager the feed uses to push to the owner's connected devices."""

    async def list_devices(self, user_id: str) -> list[Any]: ...

    async def is_connected(self, device_id: str) -> bool: ...

    async def send(self, device_id: str, message: dict[str, Any]) -> Any: ...


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _view(row: NotificationModel) -> NotificationView:
    return NotificationView(
        id=row.id,
        kind=NotificationKind(row.kind),
        level=NotificationLevel(row.level),
        title=row.title,
        body=row.body or "",
        subject_type=SubjectType(row.subject_type) if row.subject_type else None,
        subject_id=row.subject_id,
        request_id=row.request_id,
        task_id=row.task_id,
        device_id=row.device_id,
        created_at=_utc(row.created_at),
        read=row.read_at is not None,
    )


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class NotificationFeed:
    """Records, lists and marks read one user's notifications; pushes each new one to their connected devices."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        config: NotificationFeedConfig | None = None,
        devices: DeviceSender | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_factory
        self.config = config or NotificationFeedConfig()
        self._devices = devices
        self._now = clock or (lambda: datetime.now(UTC))

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    async def record(self, entry: NewNotification, *, replace_request: bool = False) -> NotificationView | None:
        """Store ``entry`` and push it. With ``replace_request``, an earlier finished/failed entry of the same request
        is updated instead (a request planned in stages ends once per stage; the feed keeps one line for it)."""
        if not self.enabled:
            return None
        now = self._now()
        async with self._sessions() as session:
            row: NotificationModel | None = None
            if replace_request and entry.request_id:
                row = (
                    await session.execute(
                        select(NotificationModel).where(
                            NotificationModel.user_id == entry.user_id,
                            NotificationModel.request_id == entry.request_id,
                            NotificationModel.kind.in_([k.value for k in REQUEST_KINDS]),
                        )
                    )
                ).scalar_one_or_none()
            if row is None:
                row = NotificationModel(id=uuid4().hex, user_id=entry.user_id)
                session.add(row)
            row.kind, row.level = entry.kind.value, entry.level.value
            row.title = _one_line(entry.title, MAX_TITLE_CHARS) or entry.kind.value
            row.body = _one_line(entry.body, MAX_BODY_CHARS)
            row.subject_type = entry.subject_type.value if entry.subject_type else None
            row.subject_id, row.request_id = entry.subject_id, entry.request_id
            row.task_id, row.device_id = entry.task_id, entry.device_id
            row.created_at, row.read_at = now, None
            await session.flush()
            await self._prune(session, entry.user_id, now)
            view = _view(row)
            await session.commit()
        await self._push(entry.user_id, view)
        return view

    async def page(self, user_id: str, *, limit: int = 50, before: datetime | None = None) -> NotificationPage:
        """The newest ``limit`` entries (older than ``before`` when given) and the unread count."""
        limit = max(1, min(limit, MAX_PAGE))
        async with self._sessions() as session:
            q = select(NotificationModel).where(NotificationModel.user_id == user_id)
            if before is not None:
                q = q.where(NotificationModel.created_at < before)
            rows = (
                (await session.execute(q.order_by(NotificationModel.created_at.desc()).limit(limit + 1)))
                .scalars()
                .all()
            )
            unread = await self._unread(session, user_id)
        items = [_view(r) for r in rows[:limit]]
        more = len(rows) > limit
        return NotificationPage(
            items=items, unread=unread, next_before=items[-1].created_at if more and items else None
        )

    async def mark_read(self, user_id: str, *, ids: list[str] | None = None, everything: bool = False) -> MarkReadOut:
        """Mark the caller's own entries read; ids that are not theirs are ignored."""
        now = self._now()
        async with self._sessions() as session:
            q = update(NotificationModel).where(
                NotificationModel.user_id == user_id, NotificationModel.read_at.is_(None)
            )
            if not everything:
                if not ids:
                    return MarkReadOut(updated=0, unread=await self._unread(session, user_id))
                q = q.where(NotificationModel.id.in_(ids[:MAX_READ_IDS]))
            result = await session.execute(q.values(read_at=now))
            await session.commit()
            return MarkReadOut(
                updated=int(getattr(result, "rowcount", 0) or 0), unread=await self._unread(session, user_id)
            )

    async def mark_subject_read(self, user_id: str, subject_type: SubjectType, subject_id: str) -> None:
        """An approval that was answered (anywhere) is no longer news."""
        async with self._sessions() as session:
            await session.execute(
                update(NotificationModel)
                .where(
                    NotificationModel.user_id == user_id,
                    NotificationModel.subject_type == subject_type.value,
                    NotificationModel.subject_id == subject_id,
                    NotificationModel.read_at.is_(None),
                )
                .values(read_at=self._now())
            )
            await session.commit()

    @staticmethod
    async def _unread(session: AsyncSession, user_id: str) -> int:
        q = select(func.count()).where(NotificationModel.user_id == user_id, NotificationModel.read_at.is_(None))
        return int((await session.execute(q)).scalar_one())

    async def _prune(self, session: AsyncSession, user_id: str, now: datetime) -> None:
        """Drop entries past the retention time, then the oldest beyond ``max_per_user``."""
        cutoff = now - timedelta(days=self.config.retention_days)
        await session.execute(
            delete(NotificationModel).where(NotificationModel.user_id == user_id, NotificationModel.created_at < cutoff)
        )
        keep = (
            select(NotificationModel.id)
            .where(NotificationModel.user_id == user_id)
            .order_by(NotificationModel.created_at.desc())
            .limit(self.config.max_per_user)
        )
        kept = {r for r in (await session.execute(keep)).scalars().all()}
        total = int(
            (await session.execute(select(func.count()).where(NotificationModel.user_id == user_id))).scalar_one()
        )
        if total > len(kept):
            await session.execute(
                delete(NotificationModel).where(NotificationModel.user_id == user_id, NotificationModel.id.not_in(kept))
            )

    async def _push(self, user_id: str, view: NotificationView) -> None:
        """Tell the owner's connected devices; a push failure never loses the entry."""
        if self._devices is None:
            return
        try:
            devices = await self._devices.list_devices(user_id)
        except Exception as exc:  # noqa: BLE001 - boundary: the entry is stored, the push is best effort
            logger.debug("notification feed: cannot list devices for push: {}", exc)
            return
        frame = {"type": PUSH_FRAME_TYPE, "notification": view.model_dump(mode="json")}
        for device in devices:
            try:
                if await self._devices.is_connected(device.id):
                    await self._devices.send(device.id, frame)
            except Exception as exc:  # noqa: BLE001 - one dead socket must not stop the rest
                logger.debug("notification feed: push to {} failed: {}", device.id, exc)

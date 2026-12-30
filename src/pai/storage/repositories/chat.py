"""ChatRepository: chat sessions and messages in the main database, including message search."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from pai.storage.models import ChatMessageModel, ChatSessionModel, DeletedSessionModel, SessionSummaryModel

#: How much of a message the sessions list reads for its preview line (the preview itself is shorter).
LAST_MESSAGE_HEAD_CHARS = 400


class SessionDeletedError(PermissionError):
    """The chat with this id was deleted: the id is not used again."""


def _json_default(value: Any) -> Any:
    """Fallback encoder for SQLAlchemy JSON columns."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _snippet(text: str, query: str, width: int) -> str:
    """A short, single-line excerpt of ``text`` around the first occurrence of ``query``."""
    flat = " ".join((text or "").split())
    at = flat.lower().find(query.lower())
    if at < 0:
        return flat[:width]
    start = max(0, at - width // 3)
    end = min(len(flat), start + width)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


class MessagePlace(BaseModel):
    """Where a stored message is."""

    session_id: str
    user_id: str
    role: str


class RemovedTurns(BaseModel):
    """What :meth:`ChatRepository.remove_from` took out of a chat."""

    text: str  # the edited message as it was sent
    request_ids: set[str]  # the requests the removed messages belonged to
    messages_left: int


def _now() -> datetime:
    return datetime.now(UTC)


def _new_id() -> str:
    return uuid.uuid4().hex


class ChatRepository:
    """Chat session + message persistence.

    Two construction modes:

      • ``ChatRepository(session)`` — uses the passed session for every
        operation. Suitable when the caller already owns an ``AsyncSession``
        (request handler, manager ``_with_session`` block).

      • ``ChatRepository(session_factory=factory)`` — opens a fresh session
        per operation. Suitable for long-lived holders like ``TaskOrchestrator``
        that outlive any single request.
    """

    def __init__(
        self,
        session: AsyncSession | None = None,
        *,
        session_factory: Callable[[], Any] | None = None,
    ) -> None:
        if session is None and session_factory is None:
            raise ValueError("ChatRepository requires either `session` or `session_factory`")
        self._bound_session = session
        self._session_factory = session_factory

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        if self._session_factory is not None:
            async with self._session_factory() as s:
                yield s
        else:
            if self._bound_session is None:
                raise RuntimeError(
                    "ChatRepository: no session available — provide either a bound session or a session_factory"
                )
            yield self._bound_session

    # ---- sessions ----

    async def get_or_create_session(
        self,
        user_id: str,
        session_id: str,
        *,
        title: str | None = None,
    ) -> ChatSessionModel:
        """Fetch the session if it belongs to `user_id`, else create it.

        If `session_id` exists but belongs to a different user, raises
        PermissionError — prevents session id guessing across users.
        """
        async with self._session() as session:
            result = await session.execute(select(ChatSessionModel).where(ChatSessionModel.id == session_id))
            existing = result.scalar_one_or_none()
            if existing is not None:
                if existing.user_id != user_id:
                    raise PermissionError(f"session {session_id} does not belong to user")
                return existing

            if await session.get(DeletedSessionModel, session_id) is not None:
                raise SessionDeletedError(session_id)

            new_session = ChatSessionModel(
                id=session_id,
                user_id=user_id,
                title=(title or "New chat")[:256],
                message_count=0,
                last_message_at=_now(),
                metadata_json={},
            )
            session.add(new_session)
            await session.flush()
            return new_session

    async def usable_session_id(self, session_id: str | None) -> str:
        """The id to store a message under: the given one, or a new one when there is none or its chat was deleted
        (another device can still have the deleted chat open)."""
        if session_id:
            async with self._session() as session:
                if await session.get(DeletedSessionModel, session_id) is None:
                    return session_id
        return uuid.uuid4().hex

    async def list_sessions(
        self,
        user_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChatSessionModel]:
        async with self._session() as session:
            result = await session.execute(
                select(ChatSessionModel)
                .where(ChatSessionModel.user_id == user_id)
                .order_by(
                    ChatSessionModel.last_message_at.desc().nullslast(),
                    ChatSessionModel.created_at.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
            return list(result.scalars().all())

    async def last_message_heads(
        self, user_id: str, session_ids: list[str], *, max_chars: int = LAST_MESSAGE_HEAD_CHARS
    ) -> dict[str, str]:
        """session id -> the start (``max_chars``) of its newest message, for the sessions list's preview line.

        One query for every session (no per-session round trip); only ``user_id``'s own sessions are read, and a
        session with no message is left out."""
        if not session_ids:
            return {}
        async with self._session() as session:
            newest = (
                select(ChatMessageModel.session_id, func.max(ChatMessageModel.created_at).label("at"))
                .join(ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id)
                .where(ChatSessionModel.user_id == user_id, ChatMessageModel.session_id.in_(session_ids))
                .group_by(ChatMessageModel.session_id)
                .subquery()
            )
            result = await session.execute(
                select(ChatMessageModel.session_id, func.substr(ChatMessageModel.content, 1, max_chars))
                .join(
                    newest,
                    and_(
                        ChatMessageModel.session_id == newest.c.session_id,
                        ChatMessageModel.created_at == newest.c.at,
                    ),
                )
                .order_by(ChatMessageModel.id)
            )
            # Two messages stamped the same instant: either is "the last one"; keep the first by id (stable).
            heads: dict[str, str] = {}
            for session_id, head in result.all():
                heads.setdefault(session_id, head or "")
            return heads

    async def search(
        self,
        user_id: str,
        query: str,
        *,
        limit: int = 30,
        snippet_chars: int = 140,
    ) -> list[dict[str, Any]]:
        """Find the user's conversations by title or message text (case-insensitive, never another user's).

        One entry per conversation: ``session``, ``title_match``, ``matches`` (messages containing the text),
        and ``snippet``/``message_id``/``role`` of the most recent matching message. Newest conversations first.
        """
        q = " ".join((query or "").split())
        if not q:
            return []
        pattern = "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        async with self._session() as session:
            titled = (
                (
                    await session.execute(
                        select(ChatSessionModel).where(
                            ChatSessionModel.user_id == user_id,
                            func.lower(ChatSessionModel.title).like(pattern, escape="\\"),
                        )
                    )
                )
                .scalars()
                .all()
            )
            rows = (
                await session.execute(
                    select(ChatMessageModel, ChatSessionModel)
                    .join(ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id)
                    .where(
                        ChatSessionModel.user_id == user_id,  # the ownership check is in the query itself
                        ChatMessageModel.role.in_(("user", "assistant")),
                        func.lower(ChatMessageModel.content).like(pattern, escape="\\"),
                    )
                    .order_by(ChatMessageModel.created_at.desc())
                    .limit(2000)
                )
            ).all()

        found: dict[str, dict[str, Any]] = {}
        for sess in titled:
            found[sess.id] = {
                "session": sess,
                "title_match": True,
                "matches": 0,
                "snippet": None,
                "message_id": None,
                "role": None,
            }
        for msg, sess in rows:
            e = found.setdefault(
                sess.id,
                {
                    "session": sess,
                    "title_match": False,
                    "matches": 0,
                    "snippet": None,
                    "message_id": None,
                    "role": None,
                },
            )
            e["matches"] += 1
            if e["snippet"] is None:  # rows are newest first
                e["snippet"], e["message_id"], e["role"] = _snippet(msg.content, q, snippet_chars), msg.id, msg.role

        def recency(e: dict[str, Any]) -> float:
            s = e["session"]
            return float((s.last_message_at or s.created_at).timestamp())

        return sorted(found.values(), key=recency, reverse=True)[:limit]

    async def get_session_with_messages(
        self,
        session_id: str,
        user_id: str,
    ) -> ChatSessionModel | None:
        async with self._session() as session:
            result = await session.execute(
                select(ChatSessionModel)
                .where(
                    ChatSessionModel.id == session_id,
                    ChatSessionModel.user_id == user_id,
                )
                .options(selectinload(ChatSessionModel.messages))
            )
            return result.scalar_one_or_none()

    async def rename_session(
        self,
        session_id: str,
        user_id: str,
        title: str,
    ) -> bool:
        async with self._session() as session:
            result = await session.execute(
                select(ChatSessionModel).where(
                    ChatSessionModel.id == session_id,
                    ChatSessionModel.user_id == user_id,
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                return False
            row.title = title[:256]
            await session.flush()
            return True

    async def retitle(self, session_id: str, user_id: str, given: str, title: str) -> None:
        """Rename the chat when it still has the title ``given`` to it from its first message (not one the user chose)."""
        async with self._session() as session:
            await session.execute(
                update(ChatSessionModel)
                .where(
                    ChatSessionModel.id == session_id,
                    ChatSessionModel.user_id == user_id,
                    ChatSessionModel.title == given[:256],
                )
                .values(title=title[:256])
            )

    async def delete_session(self, session_id: str, user_id: str) -> bool:
        async with self._session() as session:
            result = await session.execute(
                select(ChatSessionModel).where(
                    ChatSessionModel.id == session_id,
                    ChatSessionModel.user_id == user_id,
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                return False
            await session.delete(row)
            await session.flush()
            return True

    # ---- messages ----

    async def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        plan_id: str | None = None,
        task_id: str | None = None,
        status: str | None = None,
        metadata: dict[str, Any] | None = None,
        message_id: str | None = None,
    ) -> ChatMessageModel:
        """Store one message. ``message_id``: the id its sender chose (checked by the caller to be free), else a new one."""
        async with self._session() as session:
            msg = ChatMessageModel(
                id=message_id or _new_id(),
                session_id=session_id,
                role=role,
                content=content,
                plan_id=plan_id,
                task_id=task_id,
                status=status,
                metadata_json=_json_safe(metadata or {}),
                created_at=_now(),
            )
            result = await session.execute(select(ChatSessionModel).where(ChatSessionModel.id == session_id))
            chat_session = result.scalar_one_or_none()
            if chat_session is None:  # deleted while the request ran: nothing of it is stored
                return msg
            session.add(msg)
            chat_session.message_count = (chat_session.message_count or 0) + 1
            chat_session.last_message_at = msg.created_at

            await session.flush()
            return msg

    async def message_place(self, message_id: str) -> MessagePlace | None:
        """Which chat a message id is taken in (any user's: the caller compares), or None while it is free."""
        async with self._session() as session:
            query = (
                select(ChatMessageModel.session_id, ChatSessionModel.user_id, ChatMessageModel.role)
                .join(ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id)
                .where(ChatMessageModel.id == message_id)
            )
            row = (await session.execute(query)).one_or_none()
            return MessagePlace(session_id=row[0], user_id=row[1], role=row[2]) if row is not None else None

    async def remove_from(self, session_id: str, message_id: str, *, user_id: str) -> RemovedTurns | None:
        """Delete the user's own message ``message_id`` and everything after it in the chat (it was edited, ISS-0507).

        None, and nothing is touched, when the user's chat holds no such message of theirs. The running summary goes
        too when it covers a removed message. The caller commits, together with the message that takes its place.
        """
        async with self._session() as session:
            query = (
                select(ChatMessageModel, ChatSessionModel)
                .join(ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id)
                .where(
                    ChatMessageModel.id == message_id,
                    ChatMessageModel.session_id == session_id,
                    ChatMessageModel.role == "user",
                    ChatSessionModel.user_id == user_id,
                )
            )
            found = (await session.execute(query)).one_or_none()
            if found is None:
                return None
            edited, chat = found
            text = edited.content
            in_chat = ChatMessageModel.session_id == session_id
            onwards = or_(
                ChatMessageModel.created_at > edited.created_at,
                and_(ChatMessageModel.created_at == edited.created_at, ChatMessageModel.id >= edited.id),
            )
            metadata = (await session.execute(select(ChatMessageModel.metadata_json).where(in_chat, onwards))).scalars()
            requests = {str((m or {}).get("request_id") or "") for m in metadata} - {""}
            await session.execute(delete(ChatMessageModel).where(in_chat, onwards))
            left = int((await session.execute(select(func.count(ChatMessageModel.id)).where(in_chat))).scalar_one())
            chat.message_count = left
            await session.execute(
                delete(SessionSummaryModel).where(
                    SessionSummaryModel.session_id == session_id, SessionSummaryModel.covered_count > left
                )
            )
            await session.flush()
            return RemovedTurns(text=text, request_ids=requests, messages_left=left)

    # ---- NEW: recent messages for prompt injection ----

    async def message_count(self, session_id: str, *, user_id: str) -> int:
        """How many messages the user's session holds (0 for someone else's or an unknown session)."""
        async with self._session() as session:
            q = (
                select(func.count(ChatMessageModel.id))
                .join(ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id)
                .where(ChatMessageModel.session_id == session_id, ChatSessionModel.user_id == user_id)
            )
            return int((await session.execute(q)).scalar_one() or 0)

    async def messages_slice(self, session_id: str, *, user_id: str, offset: int, limit: int) -> list[ChatMessageModel]:
        """`limit` messages starting `offset` from the oldest, oldest first (the summarizer's input)."""
        if limit <= 0:
            return []
        async with self._session() as session:
            q = (
                select(ChatMessageModel)
                .join(ChatSessionModel, ChatSessionModel.id == ChatMessageModel.session_id)
                .where(ChatMessageModel.session_id == session_id, ChatSessionModel.user_id == user_id)
                .order_by(ChatMessageModel.created_at.asc(), ChatMessageModel.id.asc())
                .offset(max(0, offset))
                .limit(limit)
            )
            return list((await session.execute(q)).scalars().all())

    async def recent_messages(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        limit: int = 20,
    ) -> list[ChatMessageModel]:
        """Return the most recent messages for a session, oldest-first.

        Used by the orchestrator's chat reply path to inject conversation
        continuity into the LLM prompt. ``user_id`` is optional but
        recommended — it asserts ownership by joining through the parent
        session, preventing cross-user session-id guessing.

        Order is oldest-first so the caller can render a chronological
        transcript without reversing.
        """
        async with self._session() as session:
            q = select(ChatMessageModel).where(
                ChatMessageModel.session_id == session_id,
            )

            if user_id is not None:
                # Verify ownership by joining to the parent session row.
                q = q.join(
                    ChatSessionModel,
                    ChatSessionModel.id == ChatMessageModel.session_id,
                ).where(ChatSessionModel.user_id == user_id)

            q = q.order_by(ChatMessageModel.created_at.desc()).limit(limit)
            result = await session.execute(q)
            messages = list(result.scalars().all())
            return list(reversed(messages))

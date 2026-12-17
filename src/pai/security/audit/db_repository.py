"""The security audit log in the main database (PAI-SEC-014; closes ISS-0010).

``DbAuditRepository`` is what ``AuditLogger`` appends to when ``security.audit.persist`` is on:

- ``append`` never blocks and never touches the database: the event goes into the in-memory recent view (the same
  bounded ``InMemoryAuditRepository`` as before, so ``events`` keeps working) and onto a pending list.
- A background task writes pending events in batches every ``flush_seconds``; ``flush()`` does it at once (the admin
  route calls it before reading, so a page always includes what was just recorded). A database failure is logged,
  the batch is kept for the next try (bounded by ``MAX_PENDING``) and the in-memory copy is untouched.
- Once a day events older than ``retention_days`` are deleted.
- ``page()`` answers the admin Audit log from the table with the same filters as the in-memory ``query_rows``.

Rows store only what the screen may show: the event's fields and its SCALAR metadata without secret-looking keys
(``view.details_of``), never an authorization's raw request.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from pai.storage.models import AuditEventModel

from .models import AuditEvent, AuditEventType
from .repository import InMemoryAuditRepository
from .view import AuditCategory, AuditNames, AuditPage, AuditQuery, details_of, to_row

#: Most events waiting for the database; beyond this the oldest waiting ones are dropped (they stay in memory).
MAX_PENDING = 50_000
#: Events written per INSERT batch.
BATCH = 500
#: How often old events are deleted.
PRUNE_EVERY = timedelta(days=1)
_SEARCH_MAX = 2000


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _effect_text(effect: str | bool | None) -> str | None:
    if isinstance(effect, bool):
        return "true" if effect else "false"
    return effect


def _effect_value(text: str | None) -> str | bool | None:
    if text == "true":
        return True
    if text == "false":
        return False
    return text


def to_model(event: AuditEvent) -> AuditEventModel:
    """The table row for ``event``, with the derived columns the screen filters on."""
    row = to_row(event, AuditNames())
    search = " ".join(
        str(v)
        for v in (
            row.action,
            row.target,
            row.reason,
            row.type.value,
            row.actor_id,
            row.capability,
            row.plugin_id,
            row.device_id,
            row.task_id,
        )
        if v
    ).lower()[:_SEARCH_MAX]
    return AuditEventModel(
        id=event.event_id,
        at=_utc(event.timestamp),
        type=event.event_type.value,
        category=row.category.value,
        outcome=row.outcome.value,
        routine=row.routine,
        actor_id=row.actor_id,
        target_id=row.target_id,
        search=search,
        subject=event.subject,
        action=event.action,
        permission=event.permission,
        resource=event.resource,
        request_id=event.request_id,
        effect=_effect_text(event.effect),
        reason=event.reason,
        risk_level=event.risk_level,
        policies=list(event.policies or []),
        user_id=event.user_id,
        plugin_id=event.plugin_id,
        capability=event.capability,
        device_id=event.device_id,
        task_id=event.task_id,
        details=details_of(event.metadata or {}),
    )


def from_model(m: AuditEventModel) -> AuditEvent:
    """The event a stored row records (its metadata is the stored scalar details)."""
    return AuditEvent(
        event_id=m.id,
        event_type=AuditEventType(m.type),
        subject=m.subject,
        action=m.action,
        permission=m.permission,
        resource=m.resource,
        request_id=m.request_id or "",
        effect=_effect_value(m.effect),
        reason=m.reason,
        risk_level=m.risk_level,
        policies=list(m.policies or []),
        user_id=m.user_id,
        plugin_id=m.plugin_id,
        capability=m.capability,
        device_id=m.device_id,
        task_id=m.task_id,
        timestamp=_utc(m.at) or m.at,
        metadata=dict(m.details or {}),
    )


class DbAuditRepository:
    """Audit events in memory (recent view) and in the ``audit_events`` table (kept ``retention_days``)."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        retention_days: int,
        flush_seconds: float = 1.0,
        recent: InMemoryAuditRepository | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.retention_days = retention_days
        self.flush_seconds = flush_seconds
        self.recent = recent or InMemoryAuditRepository()
        self.dropped = 0  # events that never reached the database because too many were waiting
        self.last_error: str | None = None
        self._pending: list[AuditEvent] = []
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._last_prune: datetime | None = None

    # ------------------------------------------------------------------ the InMemoryAuditRepository surface
    @property
    def events(self) -> list[AuditEvent]:
        """The recent events held in memory (oldest first), as before."""
        return self.recent.events

    @property
    def max_events(self) -> int:
        return self.recent.max_events

    def query(self, limit: int = 100) -> list[AuditEvent]:
        return self.recent.query(limit)

    def append(self, event: AuditEvent) -> None:
        """Keep ``event`` in memory and queue it for the database. Never blocks, never raises."""
        self.recent.append(event)
        self._pending.append(event)
        if len(self._pending) > MAX_PENDING:
            extra = len(self._pending) - MAX_PENDING
            del self._pending[:extra]
            if self.dropped == 0:
                logger.warning("audit log: database writes are behind; the oldest waiting events stay in memory only")
            self.dropped += extra

    @property
    def pending(self) -> int:
        return len(self._pending)

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        """Start the background writer (idempotent)."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="audit-log-writer")

    async def stop(self) -> None:
        """Stop the writer and write what is still waiting."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.flush_seconds)
            await self.flush()
            now = datetime.now(UTC)
            if self._last_prune is None or now - self._last_prune >= PRUNE_EVERY:
                self._last_prune = now
                await self.prune(now)

    # ------------------------------------------------------------------ writing
    async def flush(self) -> int:
        """Write every waiting event; returns how many were written. On a database error the events stay waiting."""
        async with self._lock:
            written = 0
            while self._pending:
                batch = self._pending[:BATCH]
                try:
                    async with self.session_factory() as session:
                        session.add_all([to_model(e) for e in batch])
                        await session.commit()
                except SQLAlchemyError as exc:
                    self.last_error = str(exc)[:300]
                    logger.warning("audit log: {} event(s) not written to the database yet: {}", len(batch), exc)
                    return written
                del self._pending[: len(batch)]
                written += len(batch)
            self.last_error = None
            return written

    async def prune(self, now: datetime | None = None) -> int:
        """Delete events older than ``retention_days``; returns how many."""
        cutoff = (now or datetime.now(UTC)) - timedelta(days=self.retention_days)
        try:
            async with self.session_factory() as session:
                result = await session.execute(delete(AuditEventModel).where(AuditEventModel.at < cutoff))
                await session.commit()
        except SQLAlchemyError as exc:
            logger.warning("audit log: old events not pruned: {}", exc)
            return 0
        removed = int(getattr(result, "rowcount", 0) or 0)
        if removed:
            logger.info("audit log: {} event(s) older than {} days deleted", removed, self.retention_days)
        return removed

    # ------------------------------------------------------------------ reading
    @staticmethod
    def _filters(query: AuditQuery, names: AuditNames) -> list[ColumnElement[bool]]:
        t = AuditEventModel
        out: list[ColumnElement[bool]] = []
        if not query.routine:
            out.append(t.routine.is_(False))
        if query.outcome is not None:
            out.append(t.outcome == query.outcome.value)
        if query.type is not None:
            out.append(t.type == query.type.value)
        if query.user:
            out.append(or_(t.actor_id == query.user, t.target_id == query.user))
        since, until = _utc(query.since), _utc(query.until)
        if since is not None:
            out.append(t.at >= since)
        if until is not None:
            out.append(t.at <= until)
        if query.q:
            needle = query.q.strip().lower()
            matches: list[ColumnElement[bool]] = [t.search.contains(needle, autoescape=True)]
            ids = [uid for uid, email in names.users.items() if needle in email.lower()]
            ids += [did for did, name in names.devices.items() if needle in name.lower()]
            if ids:
                matches += [t.actor_id.in_(ids), t.target_id.in_(ids), t.device_id.in_(ids)]
            out.append(or_(*matches))
        return out

    async def page(self, query: AuditQuery, names: AuditNames, *, offset: int = 0, limit: int = 50) -> AuditPage:
        """One page of the stored log, newest first, with per-category counts (same contract as ``query_rows``)."""
        await self.flush()
        t = AuditEventModel
        filters = self._filters(query, names)
        where = and_(*filters) if filters else None
        async with self.session_factory() as session:
            by_cat = select(t.category, func.count()).group_by(t.category)
            if where is not None:
                by_cat = by_cat.where(where)
            counts = dict.fromkeys(AuditCategory, 0)
            for cat, n in (await session.execute(by_cat)).all():
                with contextlib.suppress(ValueError):
                    counts[AuditCategory(cat)] = int(n)
            rows_q = select(t)
            if where is not None:
                rows_q = rows_q.where(where)
            if query.category is not None:
                rows_q = rows_q.where(t.category == query.category.value)
            rows_q = rows_q.order_by(t.at.desc(), t.id.desc()).offset(offset).limit(limit)
            models: Sequence[AuditEventModel] = (await session.execute(rows_q)).scalars().all()
            kept, oldest = (await session.execute(select(func.count(), func.min(t.at)))).one()
        matched = counts[query.category] if query.category is not None else sum(counts.values())
        return AuditPage(
            rows=[to_row(from_model(m), names) for m in models],
            matched=matched,
            offset=offset,
            limit=limit,
            kept=int(kept or 0),
            capacity=None,
            oldest_at=_utc(oldest),
            persisted=True,
            retention_days=self.retention_days,
            counts=counts,
        )

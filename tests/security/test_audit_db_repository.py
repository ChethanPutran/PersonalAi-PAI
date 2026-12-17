"""The audit log in the database (pai.security.audit.db_repository, PAI-SEC-014; ISS-0010).

Writes are batched and never block ``append``; a database failure keeps events waiting and in memory; the stored log
survives a new repository (a restart), is pruned after ``retention_days``, and answers the same pages as the in-memory
``query_rows``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from pai.security.audit import db_repository as dbr
from pai.security.audit.db_repository import DbAuditRepository
from pai.security.audit.logger import AuditLogger
from pai.security.audit.models import AuditEventType
from pai.security.audit.view import AuditCategory, AuditNames, AuditOutcome, AuditQuery, query_rows
from pai.storage.models import AuditEventModel

NAMES = AuditNames({"admin": "sam@example.com", "u2": "priya@example.com"}, {"d1": "Desk Linux"})


def _record_some(log: AuditLogger) -> None:
    for i in range(4):
        log.record(
            AuditEventType.ADMIN_ACTION, user_id="admin", metadata={"action": "user_update", "target_user": f"x{i}"}
        )
    log.record(
        AuditEventType.ADMIN_ACTION,
        user_id="admin",
        metadata={"action": "user_plugin_disable", "target_user": "u2", "plugin": "web_search"},
    )
    log.record(AuditEventType.TERMINAL_DENIED, user_id="u2", device_id="d1", allowed=False, reason="switch off")
    log.record(AuditEventType.EXECUTION_COMPLETED, user_id="u2", plugin_id="files", capability="files.read")


async def test_append_queues_and_flush_writes_in_one_go(session_factory) -> None:
    repo = DbAuditRepository(session_factory, retention_days=90)
    log = AuditLogger(repo)
    _record_some(log)
    assert repo.pending == 7 and len(repo.events) == 7  # in memory at once, nothing written yet
    async with session_factory() as s:
        assert (await s.execute(select(AuditEventModel))).scalars().all() == []
    assert await repo.flush() == 7 and repo.pending == 0
    async with session_factory() as s:
        stored = (await s.execute(select(AuditEventModel))).scalars().all()
    assert len(stored) == 7
    denied = next(m for m in stored if m.type == "terminal_denied")
    assert (denied.category, denied.outcome, denied.routine, denied.effect) == ("access", "denied", False, "false")


@pytest.mark.parametrize(
    "query",
    [
        AuditQuery(),
        AuditQuery(category=AuditCategory.USERS),
        AuditQuery(outcome=AuditOutcome.DENIED),
        AuditQuery(user="u2"),
        AuditQuery(q="desk linux"),
        AuditQuery(q="PRIYA@"),
        AuditQuery(q="web_search"),
        AuditQuery(routine=True),
        AuditQuery(type=AuditEventType.TERMINAL_DENIED),
        AuditQuery(since=datetime.now(UTC) + timedelta(hours=1)),
        AuditQuery(until=(datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None)),
    ],
)
async def test_database_pages_match_the_in_memory_pages(session_factory, query: AuditQuery) -> None:
    repo = DbAuditRepository(session_factory, retention_days=90)
    _record_some(AuditLogger(repo))
    stored = await repo.page(query, NAMES, offset=0, limit=50)
    memory = query_rows(repo.events, query, NAMES, offset=0, limit=50, capacity=repo.max_events)
    assert stored.persisted and stored.retention_days == 90 and stored.kept == 7 and stored.capacity is None
    assert stored.matched == memory.matched and stored.counts == memory.counts
    assert [(r.id, r.action, r.target, r.actor) for r in stored.rows] == [
        (r.id, r.action, r.target, r.actor) for r in memory.rows
    ]


async def test_paging_is_newest_first(session_factory) -> None:
    repo = DbAuditRepository(session_factory, retention_days=90)
    log = AuditLogger(repo)
    for i in range(5):
        log.record(AuditEventType.CHANNEL_DENIED, user_id="u2", allowed=False, reason=f"r{i}")
    first = await repo.page(AuditQuery(), NAMES, offset=0, limit=2)
    second = await repo.page(AuditQuery(), NAMES, offset=2, limit=2)
    assert [r.reason for r in first.rows + second.rows] == ["r4", "r3", "r2", "r1"] and first.matched == 5


async def test_the_log_survives_a_restart(session_factory) -> None:
    before = DbAuditRepository(session_factory, retention_days=90)
    AuditLogger(before).record(AuditEventType.USAGE_LIMIT_CHANGED, user_id="admin", metadata={"target_user": "u2"})
    await before.stop()  # shutdown writes what is waiting
    after = DbAuditRepository(session_factory, retention_days=90)  # a new process: memory is empty
    assert after.events == []
    page = await after.page(AuditQuery(), NAMES)
    assert [(r.action, r.target, r.actor) for r in page.rows] == [
        ("Changed monthly limit", "priya@example.com", "sam@example.com")
    ]


async def test_a_database_failure_keeps_events_waiting_and_in_memory(session_factory) -> None:
    calls = {"n": 0}

    def broken() -> AsyncSession:
        calls["n"] += 1
        raise OperationalError("INSERT", {}, Exception("database is down"))

    repo = DbAuditRepository(broken, retention_days=90)
    AuditLogger(repo).record(AuditEventType.TERMINAL_DENIED, user_id="u2", allowed=False)
    assert await repo.flush() == 0
    assert repo.pending == 1 and len(repo.events) == 1 and "database is down" in (repo.last_error or "")
    repo.session_factory = session_factory  # the database is back
    assert await repo.flush() == 1 and repo.pending == 0 and repo.last_error is None


async def test_too_many_waiting_events_drop_the_oldest_from_the_queue_only(session_factory, monkeypatch) -> None:
    monkeypatch.setattr(dbr, "MAX_PENDING", 3)
    repo = DbAuditRepository(session_factory, retention_days=90)
    log = AuditLogger(repo)
    for i in range(5):
        log.record(AuditEventType.CHANNEL_DENIED, user_id="u2", allowed=False, reason=f"r{i}")
    assert repo.pending == 3 and repo.dropped == 2 and len(repo.events) == 5
    await repo.flush()
    page = await repo.page(AuditQuery(), NAMES)
    assert [r.reason for r in page.rows] == ["r4", "r3", "r2"]


async def test_old_events_are_pruned_after_the_retention(session_factory) -> None:
    repo = DbAuditRepository(session_factory, retention_days=30)
    log = AuditLogger(repo)
    log.record(AuditEventType.CHANNEL_DENIED, user_id="u2", allowed=False, reason="old")
    log.record(AuditEventType.CHANNEL_DENIED, user_id="u2", allowed=False, reason="new")
    await repo.flush()
    async with session_factory() as s:
        old = (await s.execute(select(AuditEventModel).where(AuditEventModel.reason == "old"))).scalar_one()
        old.at = datetime.now(UTC) - timedelta(days=31)
        await s.commit()
    assert await repo.prune() == 1
    assert [r.reason for r in (await repo.page(AuditQuery(), NAMES)).rows] == ["new"]


async def test_no_secret_or_raw_request_is_stored(session_factory) -> None:
    repo = DbAuditRepository(session_factory, retention_days=90)
    AuditLogger(repo).record(
        AuditEventType.SECURITY_CONFIGURATION_CHANGED,
        user_id="admin",
        metadata={
            "api_key": "sk-x",
            "password": "hunter2",
            "request": {"parameters": {"path": "/secret"}},
            "kind": "jwt",
        },
    )
    await repo.flush()
    async with session_factory() as s:
        stored = (await s.execute(select(AuditEventModel))).scalar_one()
    assert stored.details == {"kind": "jwt"}


async def test_the_writer_runs_in_the_background_and_stop_flushes(session_factory) -> None:
    repo = DbAuditRepository(session_factory, retention_days=90, flush_seconds=0.05)
    await repo.start()
    AuditLogger(repo).record(AuditEventType.CHANNEL_DENIED, user_id="u2", allowed=False)
    for _ in range(40):
        if repo.pending == 0:
            break
        await asyncio.sleep(0.05)
    assert repo.pending == 0
    AuditLogger(repo).record(AuditEventType.CHANNEL_DENIED, user_id="u2", allowed=False)
    await repo.stop()
    assert repo.pending == 0 and (await repo.page(AuditQuery(), NAMES)).kept == 2

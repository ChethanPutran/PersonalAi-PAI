"""The idempotency key is a UNIQUE column (the database, not only the in-process claim, stops a double run)."""

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from pai.storage.migrations import upgrade_schema
from pai.storage.repositories.task import TaskRepository
from pai.tasks.models import Task, TaskType
from pai.tasks.store import DuplicateIdempotencyKey, TaskStore


def make(key=None, name="t") -> Task:
    return Task(name=name, type=TaskType.ONE_SHOT, capability="notification.send", idempotency_key=key)


@pytest.mark.asyncio
async def test_database_refuses_a_second_task_with_the_same_key(session_factory):
    repo = TaskRepository(session_factory)
    await repo.create(make("req1:task_1"))
    with pytest.raises(DuplicateIdempotencyKey):
        await repo.create(make("req1:task_1", "again"))
    assert await repo.count() == 1


@pytest.mark.asyncio
async def test_tasks_without_a_key_do_not_collide(session_factory):
    repo = TaskRepository(session_factory)
    await repo.create(make(None, "a"))
    await repo.create(make(None, "b"))
    await repo.create(make("", "c"))
    await repo.create(make("", "d"))
    assert await repo.count() == 4


@pytest.mark.asyncio
async def test_memory_store_refuses_a_duplicate_key():
    store = TaskStore()
    await store.create(make("k"))
    with pytest.raises(DuplicateIdempotencyKey):
        await store.create(make("k"))


@pytest.mark.asyncio
async def test_migration_adds_the_column_backfills_and_keeps_the_newest_duplicate(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/old.db")
    async with engine.begin() as c:
        await c.execute(
            text(
                "CREATE TABLE tasks (id VARCHAR PRIMARY KEY, status VARCHAR(16), user_id VARCHAR, "
                "session_id VARCHAR, parent_task_id VARCHAR, created_at DATETIME, payload JSON, "
                "updated_at DATETIME)"
            )
        )
        rows = [
            ("old", "2026-01-01", "r:a"),
            ("new", "2026-02-01", "r:a"),
            ("solo", "2026-01-05", "r:b"),
            ("nokey", "2026-01-06", None),
        ]
        for tid, at, key in rows:
            await c.execute(
                text("INSERT INTO tasks (id, status, created_at, payload) VALUES (:i, 'created', :a, :p)"),
                {"i": tid, "a": at, "p": json.dumps({"idempotency_key": key})},
            )
        added = await upgrade_schema(c)
        assert "tasks.idempotency_key" in added
        got = dict((await c.execute(text("SELECT id, idempotency_key FROM tasks"))).fetchall())
        assert got == {"old": None, "new": "r:a", "solo": "r:b", "nokey": None}
        await upgrade_schema(c)  # second start: nothing changes
        with pytest.raises(IntegrityError):
            await c.execute(
                text(
                    "INSERT INTO tasks (id, status, created_at, payload, idempotency_key) "
                    "VALUES ('x', 'created', '2026-03-01', '{}', 'r:b')"
                )
            )
    await engine.dispose()


@pytest.mark.asyncio
async def test_lookup_by_key_uses_the_column_and_respects_user_and_session(session_factory):
    repo = TaskRepository(session_factory)
    t = make("r:1")
    t.user_id, t.session_id = "u1", "s1"
    await repo.create(t)
    assert (await repo.get_by_idempotency_key("r:1")).id == t.id
    assert (await repo.get_by_idempotency_key("r:1", user_id="u1", session_id="s1")).id == t.id
    assert await repo.get_by_idempotency_key("r:1", user_id="other") is None
    assert await repo.get_by_idempotency_key("r:1", session_id="other") is None
    assert await repo.get_by_idempotency_key("nope") is None and await repo.get_by_idempotency_key("") is None
    store = TaskStore()
    await store.create(t)
    assert (await store.get_by_idempotency_key("r:1", user_id="u1")).id == t.id
    assert await store.get_by_idempotency_key("r:1", user_id="x") is None

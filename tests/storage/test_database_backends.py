"""Backend selection and the dialect-neutral schema upgrade."""

from datetime import UTC

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from pai.config.models.database import DatabaseBackend, DatabaseConfig
from pai.storage.database import create_database
from pai.storage.migrations import _ddl_for, upgrade_schema


def test_sqlite_default_ok():
    assert create_database(DatabaseConfig(url="sqlite+aiosqlite:///:memory:")).url.startswith("sqlite")


def test_backend_follows_url():
    assert DatabaseConfig(backend=DatabaseBackend.POSTGRESQL, url="sqlite+aiosqlite:///:memory:").backend == "sqlite"
    assert DatabaseConfig(url="postgresql+asyncpg://u@h/db").backend == "postgresql"


def test_unsupported_scheme_rejected():
    with pytest.raises(ValueError, match="Unsupported"):
        create_database(DatabaseConfig(backend=DatabaseBackend.MYSQL, url="mysql+aiomysql://u:p@h/db"))


def test_postgres_needs_async_driver():
    with pytest.raises(ValueError, match="asyncpg"):
        create_database(DatabaseConfig(backend=DatabaseBackend.POSTGRESQL, url="postgresql://u:p@h/db"))


def test_postgres_ddl_translation():
    out = _ddl_for("BOOLEAN NOT NULL DEFAULT 0", "postgresql")
    assert out == "BOOLEAN NOT NULL DEFAULT FALSE"
    assert _ddl_for("DATETIME", "postgresql") == "TIMESTAMP WITH TIME ZONE"  # ISS-0104: same as a fresh install
    assert _ddl_for("REAL", "postgresql") == "DOUBLE PRECISION"
    with pytest.raises(ValueError):
        _ddl_for("TEXT", "mysql")


async def test_upgrade_adds_missing_column_once():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        await conn.execute(text("CREATE TABLE schedules (id VARCHAR PRIMARY KEY)"))
        first = await upgrade_schema(conn)
        second = await upgrade_schema(conn)
    await engine.dispose()
    assert {"users.display_name", "schedules.last_run_said"} <= set(first)
    assert second == []


def test_copy_makes_naive_datetimes_utc():
    from datetime import datetime

    from pai.storage import models  # noqa: F401
    from pai.storage.database import Base
    from pai.storage.sqlite_to_postgres import _fix

    t = Base.metadata.tables["users"]
    row = _fix({"created_at": datetime(2026, 12, 5, 14, 53)}, t)
    assert row["created_at"].tzinfo is UTC


def test_database_password_is_added_to_url(monkeypatch):
    from pai.config.app import Config

    monkeypatch.setenv("DATABASE__PASSWORD", "s3cr:et@x")
    cfg = Config(database={"backend": "postgresql", "url": "postgresql+asyncpg://pai@pai-database:5432/pai"})
    from sqlalchemy.engine import make_url

    assert make_url(cfg.database.url).password == "s3cr:et@x"


async def test_health_snapshot_has_no_password_and_reports_sqlite():
    db = create_database(DatabaseConfig(url="sqlite+aiosqlite:///:memory:", admin_url="http://localhost:8082"))
    h = await db.health()
    assert h["ok"] and h["backend"] == "sqlite" and h["latency_ms"] >= 0 and h["version"]
    assert h["admin_url"] == "http://localhost:8082"
    await db.close()


async def test_health_reports_down_without_leaking_the_password():
    db = create_database(DatabaseConfig(url="postgresql+asyncpg://pai:hunter2@127.0.0.1:1/pai"))
    h = await db.health()
    assert h["ok"] is False and "hunter2" not in str(h)
    await db.close()

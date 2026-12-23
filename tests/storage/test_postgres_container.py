"""The main database against a REAL PostgreSQL (the production default), started in a throwaway Docker container.

Everything else in `tests/storage` runs on SQLite or checks the DDL text only. Here the schema is created, upgraded
and a SQLite file is copied across with `pai.storage.sqlite_to_postgres`. Skipped when Docker is not usable, so it
costs nothing on a machine without it. The image matches `docker/Dockerfile.database`.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from pai.config.models.database import DatabaseConfig
from pai.storage.database import create_database
from pai.storage.migrations import upgrade_schema
from pai.storage.models import UserModel
from pai.storage.sqlite_to_postgres import copy_sqlite_to_postgres

IMAGE = "postgres:16-alpine"
PASSWORD = "pai-test-only"  # a throwaway container on a random localhost port
STARTUP_SECONDS = 60


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)


def _docker_usable() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return _docker("info", timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not _docker_usable(), reason="Docker is not available")


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    """Start PostgreSQL, wait until it accepts connections, yield an asyncpg URL, always remove the container."""
    name = f"pai-test-pg-{uuid.uuid4().hex[:8]}"
    started = _docker(
        "run", "-d", "--rm", "--name", name, "-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", "POSTGRES_USER=pai",
        "-e", "POSTGRES_DB=pai", "-p", "127.0.0.1::5432", IMAGE,
    )  # fmt: skip
    if started.returncode != 0:
        pytest.skip(f"could not start {IMAGE}: {started.stderr.strip()[:200]}")
    try:
        deadline = time.monotonic() + STARTUP_SECONDS
        # -h 127.0.0.1: the image first runs a temporary server on the unix socket only, then restarts; only the final
        # server listens on TCP, so a TCP check does not report ready too early.
        while _docker("exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "pai", "-d", "pai").returncode != 0:
            if time.monotonic() > deadline:
                pytest.fail(f"PostgreSQL did not become ready in {STARTUP_SECONDS} s")
            time.sleep(1)
        port = _docker("port", name, "5432/tcp").stdout.strip().rsplit(":", 1)[-1]
        yield f"postgresql+asyncpg://pai:{PASSWORD}@127.0.0.1:{port}/pai"
    finally:
        _docker("rm", "-f", "-v", name)  # -v: its data too


async def test_schema_is_created_upgraded_twice_and_reports_healthy(postgres_url: str) -> None:
    db = create_database(DatabaseConfig(url=postgres_url))
    try:
        await db.initialize()
        async with db.engine.begin() as conn:
            await upgrade_schema(conn)
            await upgrade_schema(conn)  # repeating changes nothing and does not fail
            tables = {
                r[0] for r in (await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")))
            }
        assert {"users", "devices", "tasks", "chat_messages"} <= tables
        health = await db.health()
        assert health["ok"] is True and health["backend"] == "postgresql"
        assert "pai-test-only" not in str(health)  # the password never shows
    finally:
        await db.close()


async def test_a_sqlite_file_is_copied_with_counts_checked_and_a_second_copy_is_refused(
    postgres_url: str, tmp_path: Path
) -> None:
    source = tmp_path / "pai.db"
    sqlite = create_database(DatabaseConfig(url=f"sqlite+aiosqlite:///{source}"))
    try:
        await sqlite.initialize()
        async with sqlite.session() as s:
            s.add_all(
                UserModel(id=f"u{i}", email=f"u{i}@example.test", hashed_password="x", is_admin=(i == 0))
                for i in range(3)
            )
            await s.commit()
    finally:
        await sqlite.close()

    copied = await copy_sqlite_to_postgres(source, postgres_url, force=True)
    assert copied["users"] == 3

    target = create_database(DatabaseConfig(url=postgres_url))
    try:
        async with target.session() as s:
            assert (await s.execute(select(func.count()).select_from(UserModel))).scalar_one() == 3
            admin = (await s.execute(select(UserModel).where(UserModel.is_admin.is_(True)))).scalar_one()
            assert admin.email == "u0@example.test"
    finally:
        await target.close()

    with pytest.raises(RuntimeError):  # the target now holds rows and --force was not given
        await copy_sqlite_to_postgres(source, postgres_url)


async def test_the_audit_log_is_written_read_and_pruned_on_postgresql(postgres_url: str) -> None:
    """ISS-0010: the audit table works on PostgreSQL too (timezone-aware times, JSON details, LIKE search)."""
    from datetime import UTC, datetime, timedelta

    from pai.security.audit.db_repository import DbAuditRepository
    from pai.security.audit.logger import AuditLogger
    from pai.security.audit.models import AuditEventType
    from pai.security.audit.view import AuditNames, AuditOutcome, AuditQuery
    from pai.storage.models import AuditEventModel

    db = create_database(DatabaseConfig(url=postgres_url))
    try:
        await db.initialize()
        tag = uuid.uuid4().hex[:8]
        repo = DbAuditRepository(db.factory, retention_days=30)
        log = AuditLogger(repo)
        uid = f"u{tag}"
        log.record(AuditEventType.TERMINAL_DENIED, user_id=uid, allowed=False, reason=f"{tag} switch off")
        log.record(AuditEventType.ADMIN_ACTION, user_id="a1", metadata={"action": "user_delete", "target_user": uid})
        await repo.stop()

        again = DbAuditRepository(db.factory, retention_days=30)  # a restart
        names = AuditNames({uid: "priya@example.test"}, {})
        page = await again.page(AuditQuery(q=tag), names)
        assert [r.action for r in page.rows] == ["Deleted user", "Terminal refused"]
        assert page.rows[0].target == "priya@example.test" and page.persisted
        assert (await again.page(AuditQuery(q=tag, outcome=AuditOutcome.DENIED), names)).matched == 1
        assert (await again.page(AuditQuery(q="PRIYA@", user=uid), names)).matched == 2

        async with db.session() as s:
            old = (
                await s.execute(select(AuditEventModel).where(AuditEventModel.reason == f"{tag} switch off"))
            ).scalar_one()
            old.at = datetime.now(UTC) - timedelta(days=31)
            await s.commit()
        assert await again.prune() >= 1
        assert (await again.page(AuditQuery(q=tag), names)).matched == 1
    finally:
        await db.close()


async def test_a_backup_restores_into_postgresql_and_moves_the_id_sequences(postgres_url: str, tmp_path: Path) -> None:
    """PAI-API-008: rows exported from SQLite land in PostgreSQL, and a new row after restore gets the next id."""
    from datetime import UTC, datetime

    from pai.backups.archive import export_database
    from pai.backups.models import BackupPart, Manifest
    from pai.backups.restore import restore_database
    from pai.storage.models import PluginAuditModel

    source = create_database(DatabaseConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'pai.db'}"))
    try:
        await source.initialize()
        async with source.session() as s:
            s.add(UserModel(id="bk1", email="bk1@example.test", hashed_password="x"))
            s.add_all(
                PluginAuditModel(user_id="bk1", device_id="d1", capability="files.list", result_status="completed")
                for _ in range(3)
            )
            await s.commit()
        out = tmp_path / "extracted"
        tables = await export_database(source.engine, out)
    finally:
        await source.close()
    manifest = Manifest(
        created_at=datetime.now(UTC), pai_version="test", database_backend="sqlite", parts=[BackupPart.DATABASE],
        tables=tables,
    )  # fmt: skip

    counts = await restore_database(manifest, out, postgres_url, force=True)  # --force: earlier tests left rows
    assert counts["users"] == 1 and counts["plugin_audit"] == 3

    target = create_database(DatabaseConfig(url=postgres_url))
    try:
        async with target.session() as s:
            s.add(PluginAuditModel(user_id="bk1", device_id="d1", capability="files.read", result_status="completed"))
            await s.commit()
            ids = (await s.execute(select(PluginAuditModel.id).order_by(PluginAuditModel.id))).scalars().all()
        assert ids == [1, 2, 3, 4]  # the sequence was moved past the restored ids
    finally:
        await target.close()

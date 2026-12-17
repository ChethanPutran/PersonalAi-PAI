"""Backups (PAI-API-008): archive build/verify, backup -> restore round trip on SQLite, retention, schedule, CLI guard."""

from __future__ import annotations

import json
import sqlite3
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from pai.backups.archive import (
    ArchiveError,
    Sources,
    decode_value,
    encode_value,
    is_secret_name,
    safe_member,
    verify_archive,
)
from pai.backups.locations import Locations
from pai.backups.models import BackupPart, BackupStatus, BackupTrigger
from pai.backups.restore import RestoreError, restore, server_running
from pai.backups.service import RUNNING_MARKER, BackupError, BackupService, last_slot, next_slot
from pai.config.models.backups import BackupSchedule, BackupsConfig
from pai.storage import models
from pai.storage.database import Base

NOW = datetime(2026, 12, 17, 10, 30, tzinfo=UTC)


async def _engine(path: Path) -> AsyncEngine:
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine


async def _seed(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            models.UserModel.__table__.insert(),
            [
                {
                    "id": "u1",
                    "email": "a@example.com",
                    "hashed_password": "h1",
                    "is_admin": True,
                    "personalization": {"likes": ["tea"]},
                    "usage_limit_usd": 2.5,
                },
                {
                    "id": "u2",
                    "email": "b@example.com",
                    "hashed_password": "h2",
                    "is_admin": False,
                    "personalization": None,
                    "usage_limit_usd": None,
                },
            ],
        )
        await conn.execute(
            models.ChatSessionModel.__table__.insert(),
            [
                {
                    "id": "c1",
                    "user_id": "u1",
                    "title": "Hello",
                    "message_count": 2,
                    "last_message_at": datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
                    "metadata_json": {},
                }
            ],
        )


def _layout(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "server"
    mem = root / "data"
    mem.mkdir(parents=True)
    for name in ("long_term", "episodic"):
        con = sqlite3.connect(mem / f"{name}.db")
        con.execute("create table t (x text)")
        con.execute("insert into t values (?)", (f"{name}-row",))
        con.commit()
        con.close()
    (root / "config").mkdir()
    (root / "config" / "overrides.yaml").write_text("appearance:\n  look: quiet\n")
    docs = root / "data" / "documents" / "abc"
    docs.mkdir(parents=True)
    (docs / "doc_1.bin").write_bytes(b"\x00\x01binary")
    (docs / ".env").write_text("SECRET=1")  # never copied
    (docs / "server.key").write_text("k")  # never copied
    notes = root / "data" / "notes" / "u1"
    notes.mkdir(parents=True)
    (notes / "n1.json").write_text('{"title": "x"}')
    (root / ".env").write_text("LLM_PROVIDER__API_KEY=sk-secret")
    return {
        "root": root,
        "backups": root / "data" / "backups",
        "long_term": mem / "long_term.db",
        "episodic": mem / "episodic.db",
        "overrides": root / "config" / "overrides.yaml",
        "documents": root / "data" / "documents",
        "notes": root / "data" / "notes",
    }


def _service(engine: AsyncEngine, lay: dict[str, Path], **cfg: Any) -> BackupService:
    config = BackupsConfig(**cfg)

    def sources(c: BackupsConfig) -> Sources:
        return Sources(
            engine=engine,
            database_backend="sqlite",
            memory_dbs={"long_term": lay["long_term"], "episodic": lay["episodic"]},
            overrides_file=lay["overrides"],
            file_dirs={"documents": lay["documents"], "notes": lay["notes"]},
            include_files=c.include_files,
        )

    return BackupService(config, lay["backups"], sources, clock=lambda: NOW)


def _locations(lay: dict[str, Path]) -> Locations:
    return Locations(
        backups_dir=lay["backups"],
        memory_dbs={"long_term": lay["long_term"], "episodic": lay["episodic"]},
        overrides_file=lay["overrides"],
        file_dirs={"documents": lay["documents"], "notes": lay["notes"]},
    )


def test_value_codec_round_trip() -> None:
    when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert decode_value(encode_value(when), "DateTime") == when
    assert decode_value(encode_value(b"\x00\xff"), "LargeBinary") == b"\x00\xff"
    assert decode_value(encode_value({"a": 1}), "JSON") == {"a": 1}
    assert decode_value(None, "DateTime") is None


def test_member_and_secret_names() -> None:
    assert safe_member("db/users.jsonl") and safe_member("manifest.json")
    for bad in ("../x", "/etc/passwd", "db/../../x", "other/x", "db", "files\\x"):
        assert not safe_member(bad)
    assert is_secret_name(".env") and is_secret_name("prod.env.bak") and is_secret_name("tls.pem")
    assert not is_secret_name("notes.json")


async def test_backup_then_restore_round_trip(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    await _seed(engine)
    svc = _service(engine, lay)
    await svc.start()
    try:
        rec = await svc.create(BackupTrigger.MANUAL, started_by="u1")
    finally:
        await svc.shutdown()
        await engine.dispose()
    assert rec.status is BackupStatus.SUCCEEDED, rec.error
    assert set(rec.parts) == {BackupPart.DATABASE, BackupPart.MEMORY, BackupPart.SETTINGS, BackupPart.FILES}
    archive = lay["backups"] / rec.file
    assert archive.stat().st_mode & 0o777 == 0o600

    names = tarfile.open(archive).getnames()
    assert names[0] == "manifest.json"
    assert not any(".env" in n or n.endswith(".key") for n in names)  # secrets never go in
    blob = b"".join(tarfile.open(archive).extractfile(m).read() for m in tarfile.open(archive).getmembers())
    assert b"sk-secret" not in blob

    # restore into a fresh server: new empty database, no memory stores, no settings, no files
    target = _layout(tmp_path / "new")
    for key in ("long_term", "episodic", "overrides"):
        target[key].unlink()
    for key in ("documents", "notes"):
        import shutil

        shutil.rmtree(target[key])
    url = f"sqlite+aiosqlite:///{tmp_path / 'restored.db'}"
    config = SimpleNamespace(database=SimpleNamespace(url=url))
    lines = await _restore(archive, config, _locations(target), force=False)
    assert lines[0].startswith("database: ")

    check = create_async_engine(url)
    async with check.connect() as conn:
        users = (await conn.execute(select(models.UserModel.__table__).order_by("id"))).mappings().all()
        chats = (await conn.execute(select(models.ChatSessionModel.__table__))).mappings().all()
    await check.dispose()
    assert [u["email"] for u in users] == ["a@example.com", "b@example.com"]
    assert users[0]["personalization"] == {"likes": ["tea"]} and users[0]["usage_limit_usd"] == 2.5
    assert chats[0]["last_message_at"].replace(tzinfo=UTC) == datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    con = sqlite3.connect(target["episodic"])
    assert con.execute("select x from t").fetchone() == ("episodic-row",)
    con.close()
    assert target["overrides"].read_text() == "appearance:\n  look: quiet\n"
    assert (target["documents"] / "abc" / "doc_1.bin").read_bytes() == b"\x00\x01binary"
    assert not (target["documents"] / "abc" / ".env").exists()
    assert (target["notes"] / "u1" / "n1.json").is_file()


async def _restore(archive: Path, config: Any, locations: Locations, *, force: bool) -> list[str]:
    return await restore(archive, config, None, force=force, locations=locations)


async def test_restore_refuses_existing_data_without_force(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    await _seed(engine)
    svc = _service(engine, lay, include_files=False)
    await svc.start()
    rec = await svc.create(BackupTrigger.MANUAL)
    await svc.shutdown()
    archive = lay["backups"] / rec.file
    url = f"sqlite+aiosqlite:///{tmp_path / 'pai.db'}"  # the same, non-empty database
    config = SimpleNamespace(database=SimpleNamespace(url=url))
    target = _locations(lay)
    with pytest.raises(RestoreError, match="already exists"):
        await _restore(archive, config, target, force=False)
    for p in (lay["long_term"], lay["episodic"], lay["overrides"]):
        p.unlink()
    with pytest.raises(RestoreError, match="already has rows"):
        await _restore(archive, config, target, force=False)
    lines = await _restore(archive, config, target, force=True)  # --force replaces the rows
    assert "2 rows" in lines[0] or "3 rows" in lines[0]
    await engine.dispose()


async def test_restore_refuses_while_server_runs(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    lay["backups"].mkdir(parents=True)
    (lay["backups"] / RUNNING_MARKER).write_text("{}")
    assert server_running(_locations(lay))
    with pytest.raises(RestoreError, match="running"):
        await _restore(tmp_path / "x.tar.gz", SimpleNamespace(), _locations(lay), force=True)
    old = datetime.now(UTC) - timedelta(minutes=10)
    import os

    os.utime(lay["backups"] / RUNNING_MARKER, (old.timestamp(), old.timestamp()))
    assert not server_running(_locations(lay))


async def test_damaged_archive_is_refused(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    await _seed(engine)
    svc = _service(engine, lay, include_files=False)
    await svc.start()
    rec = await svc.create(BackupTrigger.MANUAL)
    await svc.shutdown()
    await engine.dispose()
    archive = lay["backups"] / rec.file
    verify_archive(archive)  # intact

    # rebuild with one member changed but the old manifest
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(archive) as src, tarfile.open(bad, "w:gz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read()
            if m.name == "db/users.jsonl":
                data = data.replace(b"a@example.com", b"x@example.com")
            import io

            m.size = len(data)
            dst.addfile(m, io.BytesIO(data))
    with pytest.raises(ArchiveError, match="checksum"):
        verify_archive(bad)

    # an extra member that tries to climb out
    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(archive) as src, tarfile.open(evil, "w:gz") as dst:
        for m in src.getmembers():
            dst.addfile(m, src.extractfile(m))
        import io

        info = tarfile.TarInfo("files/../../escape.txt")
        info.size = 1
        dst.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ArchiveError, match="unexpected member"):
        verify_archive(evil, extract_to=tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


async def test_retention_keeps_last_n_and_records_failures(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    times = iter(NOW + timedelta(minutes=i) for i in range(100))
    svc = _service(engine, lay, keep_last=2, include_files=False)
    svc._now = lambda: next(times)
    await svc.start()
    ids = [(await svc.create(BackupTrigger.MANUAL)).id for _ in range(4)]
    ok = [r for r in svc.records() if r.status is BackupStatus.SUCCEEDED]
    assert [r.id for r in ok] == ids[:1:-1]  # the newest two, newest first
    assert sorted(p.name for p in lay["backups"].glob("pai-backup-*")) == sorted(r.file for r in ok)

    def broken(_c: BackupsConfig) -> Sources:
        raise RuntimeError("disk full")

    svc._sources = broken
    rec = await svc.create(BackupTrigger.SCHEDULE)
    assert rec.status is BackupStatus.FAILED and "disk full" in (rec.error or "")
    assert not list(lay["backups"].glob(".staging-*")) and not list(lay["backups"].glob("*.tmp"))
    await svc.shutdown()
    await engine.dispose()

    # a fresh service reads the same list back; an interrupted run is marked failed
    index = json.loads((lay["backups"] / "index.json").read_text())
    index.append({**index[-1], "id": "20261217T120000Z", "status": "running", "file": None})
    (lay["backups"] / "index.json").write_text(json.dumps(index))
    again = _service(engine, lay)
    await again.start()
    assert any(r.id == "20261217T120000Z" and r.status is BackupStatus.FAILED for r in again.records())
    await again.shutdown()


async def test_archive_path_and_delete_take_ids_only(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    svc = _service(engine, lay, include_files=False)
    await svc.start()
    rec = await svc.create(BackupTrigger.MANUAL)
    assert svc.archive_path(rec.id).name == rec.file
    for bad in ("../index", "../../etc/passwd", "index.json", "20261217T103000Z/../x"):
        with pytest.raises(BackupError):
            svc.archive_path(bad)
    svc.delete(rec.id)
    assert not list(lay["backups"].glob("pai-backup-*"))
    with pytest.raises(BackupError):
        svc.delete(rec.id)
    await svc.shutdown()
    await engine.dispose()


async def test_one_backup_at_a_time(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    svc = _service(engine, lay)
    await svc._lock.acquire()
    with pytest.raises(BackupError, match="already running"):
        await svc.create(BackupTrigger.MANUAL)
    svc._lock.release()
    await engine.dispose()


def test_schedule_slots() -> None:
    daily = BackupsConfig(enabled=True, at="03:00")
    assert last_slot(NOW, daily) == datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
    assert next_slot(NOW, daily) == datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
    early = datetime(2026, 12, 17, 2, 0, tzinfo=UTC)
    assert last_slot(early, daily) == datetime(2026, 12, 16, 3, 0, tzinfo=UTC)
    weekly = BackupsConfig(enabled=True, schedule=BackupSchedule.WEEKLY, at="03:00", weekday=0)  # Mondays
    assert last_slot(NOW, weekly) == datetime(2026, 12, 14, 3, 0, tzinfo=UTC)  # 17 Dec 2026 is a Thursday
    assert next_slot(NOW, weekly) == datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
    with pytest.raises(ValueError):
        BackupsConfig(at="25:00")


async def test_due_runs_once_per_slot_and_not_when_off(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    engine = await _engine(tmp_path / "pai.db")
    svc = _service(engine, lay, enabled=True, at="09:00", include_files=False)  # 10:30 now: within catch-up
    await svc.start()
    assert svc._due()
    await svc.create(BackupTrigger.SCHEDULE)
    assert not svc._due()
    svc.update_config(BackupsConfig(enabled=False))
    assert not svc._due() and svc.next_run() is None
    svc.update_config(BackupsConfig(enabled=True, at="01:00"))  # 9.5 h ago: missed beyond catch-up
    assert not svc._due()
    await svc.shutdown()
    await engine.dispose()

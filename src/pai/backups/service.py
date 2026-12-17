"""BackupService: "Back up now", the schedule, the list of runs and how many archives are kept (PAI-API-008).

One backup runs at a time. Each run stages the parts in a private folder, packs them into
``pai-backup-<UTC time>.tar.gz`` (written as ``.tmp`` and renamed only when complete, so a half archive is never
listed), records the run in ``index.json`` and deletes archives beyond ``keep_last``. A run cut short by a restart is
marked failed at the next start.

While the server runs it keeps ``.server-running`` fresh in the backups folder; ``pai-restore-backup`` refuses to run
while that file is recent, so a restore never writes under a live server sharing the same data folder.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from loguru import logger

from pai.backups.archive import Sources, export_database, pack, stage_files
from pai.backups.models import (
    BackupPart,
    BackupRecord,
    BackupStatus,
    BackupTrigger,
    Manifest,
)
from pai.config.models.backups import BackupSchedule, BackupsConfig
from pai.version import RUNTIME_VERSION

INDEX_FILE = "index.json"
RUNNING_MARKER = ".server-running"
ARCHIVE_PREFIX = "pai-backup-"
ARCHIVE_SUFFIX = ".tar.gz"
ID_RE = re.compile(r"^\d{8}T\d{6}Z(-\d{1,3})?$")
LOOP_SECONDS = 30.0
CATCH_UP = timedelta(hours=6)  # a scheduled time missed while the server was down is made up within this window
KEEP_FAILED = 20
ERROR_CHARS = 300


class BackupError(Exception):
    """A backup request that cannot be done (one is already running, unknown id...)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def archive_name(backup_id: str) -> str:
    """The archive file name of a backup id."""
    return f"{ARCHIVE_PREFIX}{backup_id}{ARCHIVE_SUFFIX}"


def last_slot(now: datetime, config: BackupsConfig) -> datetime:
    """The most recent scheduled time at or before ``now`` (UTC)."""
    hour, minute = (int(x) for x in config.at.split(":"))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if config.schedule is BackupSchedule.WEEKLY:
        slot -= timedelta(days=(slot.weekday() - config.weekday) % 7)
        if slot > now:
            slot -= timedelta(days=7)
    elif slot > now:
        slot -= timedelta(days=1)
    return slot


def next_slot(now: datetime, config: BackupsConfig) -> datetime:
    """The next scheduled time after ``now``."""
    step = timedelta(days=7 if config.schedule is BackupSchedule.WEEKLY else 1)
    return last_slot(now, config) + step


class BackupService:
    """Runs and lists backups; owns the backups folder."""

    def __init__(
        self,
        config: BackupsConfig,
        directory: Path,
        sources: Callable[[BackupsConfig], Sources],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.directory = Path(directory)
        self._sources = sources
        self._now = clock or (lambda: datetime.now(UTC))
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._records: list[BackupRecord] = []

    # ── state ────────────────────────────────────────────────────────────────
    def _load(self) -> None:
        path = self.directory / INDEX_FILE
        if not path.is_file():
            self._records = []
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._records = [BackupRecord.model_validate(r) for r in raw]
        except (OSError, ValueError) as exc:
            logger.warning("backups: index.json unreadable ({}); starting a new list", exc)
            self._records = []

    def _save(self) -> None:
        path = self.directory / INDEX_FILE
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps([r.model_dump(mode="json") for r in self._records], indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _recover(self) -> None:
        """Runs cut short by a restart are failed; leftover staging folders and half archives are removed."""
        changed = False
        for r in self._records:
            if r.status is BackupStatus.RUNNING:
                r.status, r.error, r.finished_at = BackupStatus.FAILED, "the server stopped during the backup", None
                changed = True
        for leftover in self.directory.glob(".staging-*"):
            shutil.rmtree(leftover, ignore_errors=True)
        for leftover in self.directory.glob(f"{ARCHIVE_PREFIX}*.tmp"):
            leftover.unlink(missing_ok=True)
        if changed:
            self._save()

    def update_config(self, config: BackupsConfig) -> None:
        """Apply a reloaded ``backups:`` section (the folder stays the one chosen at start)."""
        self.config = config

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def records(self) -> list[BackupRecord]:
        """Newest first."""
        return sorted(self._records, key=lambda r: r.started_at, reverse=True)

    def next_run(self) -> datetime | None:
        return next_slot(self._now(), self.config) if self.config.enabled else None

    def archive_path(self, backup_id: str) -> Path:
        """The archive of a finished backup; BackupError(404) for anything else (ids are checked, never paths)."""
        if not ID_RE.match(backup_id):
            raise BackupError("unknown backup", status=404)
        rec = next((r for r in self._records if r.id == backup_id), None)
        if rec is None or rec.status is not BackupStatus.SUCCEEDED or not rec.file:
            raise BackupError("unknown backup", status=404)
        path = (self.directory / rec.file).resolve()
        if path.parent != self.directory.resolve() or not path.is_file():
            raise BackupError("the archive file is missing", status=404)
        return path

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        """Recover from an interrupted run and start the schedule loop. The folder is created by the first backup
        (or now, when the schedule is on), so a server that never backs up leaves nothing behind."""
        if self.config.enabled:
            self._ensure_dir()
        if self.directory.is_dir():
            self._load()
            self._recover()
            self._touch_marker()
        self._task = asyncio.create_task(self._loop(), name="backups.schedule")

    async def shutdown(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        (self.directory / RUNNING_MARKER).unlink(missing_ok=True)

    def _ensure_dir(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            self.directory.chmod(0o700)

    def _touch_marker(self) -> None:
        if not self.directory.is_dir():
            return  # no backups folder yet: nothing a restore could read from it
        marker = self.directory / RUNNING_MARKER
        try:
            marker.write_text(
                json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "at": self._now().isoformat()}),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("backups: cannot write {}: {}", marker, exc)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(LOOP_SECONDS)
            self._touch_marker()
            try:
                if self._due():
                    await self.create(BackupTrigger.SCHEDULE)
            except BackupError:
                pass  # a manual backup is running; the next tick sees the slot is still due
            except Exception:  # noqa: BLE001 - the schedule loop must survive a bad run; the run itself is recorded
                logger.exception("backups: scheduled backup crashed")

    def _due(self) -> bool:
        if not self.config.enabled or self.running:
            return False
        now = self._now()
        slot = last_slot(now, self.config)
        if now - slot > CATCH_UP:
            return False
        return not any(r.trigger is BackupTrigger.SCHEDULE and r.started_at >= slot for r in self._records)

    # ── actions ──────────────────────────────────────────────────────────────
    def _new_id(self) -> str:
        base = self._now().strftime("%Y%m%dT%H%M%SZ")
        ids = {r.id for r in self._records}
        if base not in ids:
            return base
        n = 1
        while f"{base}-{n}" in ids:
            n += 1
        return f"{base}-{n}"

    async def create(self, trigger: BackupTrigger, started_by: str | None = None) -> BackupRecord:
        """Run one backup now and return its record (failed runs are recorded too, never raised)."""
        if self._lock.locked():
            raise BackupError("a backup is already running", status=409)
        async with self._lock:
            rec = BackupRecord(
                id=self._new_id(),
                status=BackupStatus.RUNNING,
                trigger=trigger,
                started_at=self._now(),
                started_by=started_by,
            )
            self._ensure_dir()
            self._records.append(rec)
            self._save()
            staging = self.directory / f".staging-{rec.id}"
            tmp = self.directory / f"{archive_name(rec.id)}.tmp"
            try:
                sources = self._sources(self.config)
                staging.mkdir(parents=True)
                tables = await export_database(sources.engine, staging)
                parts = [BackupPart.DATABASE, *await asyncio.to_thread(stage_files, sources, staging)]
                manifest = Manifest(
                    created_at=rec.started_at,
                    pai_version=RUNTIME_VERSION,
                    database_backend=sources.database_backend,
                    parts=parts,
                    tables=tables,
                )
                result = await asyncio.to_thread(pack, staging, manifest, tmp)
                final = self.directory / archive_name(rec.id)
                os.replace(tmp, final)
                rec.status, rec.file, rec.size, rec.sha256 = (
                    BackupStatus.SUCCEEDED,
                    final.name,
                    result.size,
                    result.sha256,
                )
                rec.parts, rec.tables, rec.rows = parts, len(tables), sum(t.rows for t in tables)
                logger.info("backup {} done: {} bytes, {} tables, {} rows", rec.id, rec.size, rec.tables, rec.rows)
            except Exception as exc:  # noqa: BLE001 - any failure is recorded on the run and shown on the admin page
                logger.exception("backup {} failed", rec.id)
                rec.status, rec.error = BackupStatus.FAILED, (str(exc) or type(exc).__name__)[:ERROR_CHARS]
                tmp.unlink(missing_ok=True)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
                rec.finished_at = self._now()
                self._prune()
                self._save()
            return rec

    def delete(self, backup_id: str) -> None:
        """Delete one backup (its archive and its record)."""
        if self.running and any(r.id == backup_id and r.status is BackupStatus.RUNNING for r in self._records):
            raise BackupError("this backup is still running", status=409)
        rec = next((r for r in self._records if r.id == backup_id), None)
        if rec is None or not ID_RE.match(backup_id):
            raise BackupError("unknown backup", status=404)
        if rec.file:
            (self.directory / archive_name(rec.id)).unlink(missing_ok=True)
        self._records.remove(rec)
        self._save()

    def _prune(self) -> None:
        """Keep the newest ``keep_last`` successful archives and the newest failed records."""
        ok = [r for r in self.records() if r.status is BackupStatus.SUCCEEDED]
        for old in ok[self.config.keep_last :]:
            (self.directory / archive_name(old.id)).unlink(missing_ok=True)
            self._records.remove(old)
            logger.info("backup {} deleted (keep_last {})", old.id, self.config.keep_last)
        failed = [r for r in self.records() if r.status is BackupStatus.FAILED]
        for old in failed[KEEP_FAILED:]:
            self._records.remove(old)

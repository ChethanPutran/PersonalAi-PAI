"""Typed records of the backup feature: the archive manifest and the entries the admin page lists (PAI-API-008)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

MANIFEST_NAME = "manifest.json"
FORMAT_VERSION = 1


class BackupStatus(StrEnum):
    """Where one backup run ended."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class BackupTrigger(StrEnum):
    """Who started a backup."""

    MANUAL = "manual"
    SCHEDULE = "schedule"


class BackupPart(StrEnum):
    """What an archive holds; the admin page words them ("Settings, users, notes and documents")."""

    DATABASE = "database"  # every table of the main database (users, devices, chats, schedules, ...)
    MEMORY = "memory"  # the long-term and episodic memory stores
    SETTINGS = "settings"  # config/overrides.yaml (what the admin panel saved)
    FILES = "files"  # uploaded documents and note files


class ColumnInfo(BaseModel):
    """One column of an exported table, as the restore needs it."""

    name: str
    type: str  # the SQLAlchemy type name (DateTime, Integer, JSON, LargeBinary, ...)


class TableExport(BaseModel):
    """One exported table: its file inside the archive and how many rows it holds."""

    name: str
    member: str  # e.g. db/users.jsonl
    rows: int
    columns: list[ColumnInfo]


class FileEntry(BaseModel):
    """One member of the archive with its checksum."""

    member: str
    size: int
    sha256: str


class Manifest(BaseModel):
    """``manifest.json``: what the archive holds and the checksum of every other member."""

    format_version: int = FORMAT_VERSION
    created_at: datetime
    pai_version: str
    database_backend: str  # sqlite | postgresql
    parts: list[BackupPart]
    tables: list[TableExport] = Field(default_factory=list)
    files: list[FileEntry] = Field(default_factory=list)


class BackupRecord(BaseModel):
    """One backup run, as the admin page lists it (kept in ``<backups dir>/index.json``)."""

    id: str
    status: BackupStatus
    trigger: BackupTrigger
    started_at: datetime
    finished_at: datetime | None = None
    file: str | None = None  # archive name inside the backups folder; None while running or after a failure
    size: int = 0
    sha256: str | None = None
    parts: list[BackupPart] = Field(default_factory=list)
    tables: int = 0
    rows: int = 0
    error: str | None = None
    started_by: str | None = None  # admin user id for manual backups


class BackupList(BaseModel):
    """``GET /admin/backups``: the schedule, the runs, and where they are kept."""

    enabled: bool
    schedule: str
    at: str
    weekday: int
    keep_last: int
    include_files: bool
    directory: str
    next_run: datetime | None
    running: bool
    backups: list[BackupRecord]
    restore_command: str


class ScheduleChange(BaseModel):
    """``PUT /admin/backups/schedule``: the admin page's Schedule card (saved to overrides.yaml, applied live)."""

    enabled: bool | None = None
    schedule: str | None = None
    at: str | None = None
    weekday: int | None = None
    keep_last: int | None = None
    include_files: bool | None = None

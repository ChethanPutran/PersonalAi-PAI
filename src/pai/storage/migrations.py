"""Lightweight, idempotent schema upgrades for existing databases (SQLite and PostgreSQL).

``Base.metadata.create_all`` creates missing TABLES but never adds a COLUMN to a table that
already exists, so a database created by an older release would crash on the new ORM
columns. Each migration below is "add this column if it is not there yet": safe to run on
every start, and a no-op on a fresh database.
"""
from __future__ import annotations

from typing import List, NamedTuple

from loguru import logger
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection


class AddColumn(NamedTuple):
    table: str
    column: str
    ddl: str          # column definition written in SQLite spelling (see _ddl_for); NOT NULL columns must carry a DEFAULT


MIGRATIONS: List[AddColumn] = [
    # scheduled plugin calls
    AddColumn("schedules", "requires_consent", "BOOLEAN NOT NULL DEFAULT 0"),
    AddColumn("schedules", "risk", "VARCHAR(16) NOT NULL DEFAULT 'low'"),
    AddColumn("schedules", "executor", "VARCHAR(32)"),
    AddColumn("schedules", "consent_granted_at", "DATETIME"),
    AddColumn("schedules", "consent_expires_at", "DATETIME"),
    AddColumn("schedules", "consent_granted_by", "VARCHAR"),
    AddColumn("schedules", "consent_binding_hash", "VARCHAR(64)"),
    AddColumn("schedules", "last_run_at", "DATETIME"),
    AddColumn("schedules", "last_run_status", "VARCHAR(24)"),
    AddColumn("schedules", "last_run_error", "TEXT"),
    AddColumn("schedules", "last_task_id", "VARCHAR"),
    AddColumn("schedules", "misfire_grace_seconds", "INTEGER"),
    # what the user allowed on the device for each installed plugin (device-reported, advisory)
    AddColumn("device_plugins", "permissions", "JSON"),
    AddColumn("device_plugins", "permissions_reported_at", "DATETIME"),
    # the user's configuration of the plugin on that device (configSchema values)
    AddColumn("device_plugins", "config", "JSON"),
    # notes: ids of linked notes
    AddColumn("notes", "links", "JSON"),
    # user profile
    AddColumn("users", "display_name", "VARCHAR(80)"),
    AddColumn("users", "timezone", "VARCHAR(64)"),
    AddColumn("users", "locale", "VARCHAR(16)"),
    AddColumn("users", "personalization", "JSON"),
    # monthly LLM spend limit (USD) an admin sets per account; NULL = server default
    AddColumn("users", "usage_limit_usd", "REAL"),
    # the user's chosen assistant voice
    AddColumn("users", "voice_prefs", "JSON"),
    # per-device switches for remote plugin install / invocation (off by default)
    AddColumn("devices", "allow_remote_install", "BOOLEAN NOT NULL DEFAULT 0"),
    AddColumn("devices", "allow_remote_invoke", "BOOLEAN NOT NULL DEFAULT 0"),
    # live log channels: lines of files on this device may leave it (off by default)
    AddColumn("devices", "allow_log_streaming", "BOOLEAN NOT NULL DEFAULT 0"),
    # live terminal: the owner may open a shell on this device (off by default)
    AddColumn("devices", "allow_terminal", "BOOLEAN NOT NULL DEFAULT 0"),
    # resource reporting (ON by default: existing devices start sharing; the owner can switch it off)
    AddColumn("devices", "allow_resource_reporting", "BOOLEAN NOT NULL DEFAULT 1"),
    AddColumn("devices", "resource_profile", "JSON"),
    # managed cloud server compute quota (seconds run this month; an admin's hours limit, NULL = default)
    AddColumn("managed_servers", "usage_month", "VARCHAR(7)"),
    AddColumn("managed_servers", "usage_seconds", "INTEGER NOT NULL DEFAULT 0"),
    AddColumn("managed_servers", "hours_limit", "REAL"),
    # the owner's choices for the device agent inside the container (log level, intervals)
    AddColumn("managed_servers", "agent_settings", "JSON"),
]


def _ddl_for(ddl: str, dialect: str) -> str:
    """Translate the SQLite spelling used in MIGRATIONS to the dialect's own types."""
    if dialect == "sqlite":
        return ddl
    if dialect == "postgresql":
        return (ddl.replace("DEFAULT 0", "DEFAULT FALSE")
                   .replace("DEFAULT 1", "DEFAULT TRUE")
                   .replace("DATETIME", "TIMESTAMP")
                   .replace("REAL", "DOUBLE PRECISION"))
    raise ValueError(f"no schema upgrade support for dialect {dialect!r}")


async def upgrade_schema(conn: AsyncConnection) -> List[str]:
    """Add every missing column. Returns "table.column" for each one added."""
    dialect = conn.dialect.name
    tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    added: List[str] = []
    for m in MIGRATIONS:
        if m.table not in tables:          # create_all makes it with all columns
            continue
        cols = await conn.run_sync(lambda c, t=m.table: {x["name"] for x in inspect(c).get_columns(t)})
        if m.column in cols:
            continue
        # Table names/DDL come from the constant list above, never from input.
        await conn.execute(text(f"ALTER TABLE {m.table} ADD COLUMN {m.column} {_ddl_for(m.ddl, dialect)}"))
        added.append(f"{m.table}.{m.column}")
    if added:
        logger.info("Database upgraded: added columns {}", ", ".join(added))
    return added


upgrade_sqlite_schema = upgrade_schema      # old name

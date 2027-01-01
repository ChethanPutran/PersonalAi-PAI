"""Lightweight, idempotent schema upgrades for existing databases (SQLite and PostgreSQL).

``Base.metadata.create_all`` creates missing TABLES but never adds a COLUMN to a table that
already exists, so a database created by an older release would crash on the new ORM
columns. Each migration below is "add this column if it is not there yet": safe to run on
every start, and a no-op on a fresh database.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from loguru import logger
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection


class AddColumn(NamedTuple):
    table: str
    column: str
    ddl: str  # column definition written in SQLite spelling (see _ddl_for); NOT NULL columns must carry a DEFAULT


MIGRATIONS: list[AddColumn] = [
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
    AddColumn("schedules", "last_run_said", "TEXT"),
    # what the user allowed on the device for each installed plugin (device-reported, advisory)
    AddColumn("device_plugins", "permissions", "JSON"),
    AddColumn("device_plugins", "permissions_reported_at", "DATETIME"),
    # the user's configuration of the plugin on that device (configSchema values)
    AddColumn("device_plugins", "config", "JSON"),
    # notes: ids of linked notes
    AddColumn("notes", "links", "JSON"),
    # skill runs that stop at a checkpoint: the chat that answers, and since when they wait
    AddColumn("skill_runs", "session_id", "VARCHAR(128)"),
    AddColumn("skill_runs", "waiting_since", "DATETIME"),
    # a user's copy of a built-in skill
    AddColumn("skills", "forked_from", "VARCHAR(80)"),
    AddColumn("skills", "forked_from_version", "INTEGER"),
    # user profile
    AddColumn("users", "display_name", "VARCHAR(80)"),
    AddColumn("users", "timezone", "VARCHAR(64)"),
    AddColumn("users", "locale", "VARCHAR(16)"),
    AddColumn("users", "personalization", "JSON"),
    # monthly LLM spend limit (USD) an admin sets per account; NULL = server default
    AddColumn("users", "usage_limit_usd", "REAL"),
    # the user's chosen assistant voice
    AddColumn("users", "voice_prefs", "JSON"),
    AddColumn("users", "tokens_valid_after", "BIGINT"),
    # admin-issued password reset code (hash + expiry, PAI-SEC-013)
    AddColumn("users", "password_reset_hash", "VARCHAR(64)"),
    AddColumn("users", "password_reset_expires_at", "BIGINT"),
    AddColumn("users", "two_factor_secret", "TEXT"),
    AddColumn("users", "two_factor_enabled_at", "BIGINT"),
    AddColumn("users", "two_factor_recovery", "JSON"),
    AddColumn("users", "two_factor_last_step", "BIGINT"),
    # account waiting for admin approval (PAI-SEC-016); every existing account is active
    AddColumn("users", "status", "VARCHAR(16) NOT NULL DEFAULT 'active'"),
    # persistent wrong-code back-off of the two-step sign-in (ISS-0443)
    AddColumn("users", "two_factor_failures", "INTEGER"),
    AddColumn("users", "two_factor_locked_until", "BIGINT"),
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
    # folders the device reported about itself (advisory, PAI-PLG-015)
    AddColumn("devices", "known_folders", "JSON"),
    AddColumn("devices", "known_folders_reported_at", "DATETIME"),
    # managed cloud server compute quota (seconds run this month; an admin's hours limit, NULL = default)
    AddColumn("managed_servers", "usage_month", "VARCHAR(7)"),
    AddColumn("managed_servers", "usage_seconds", "INTEGER NOT NULL DEFAULT 0"),
    AddColumn("managed_servers", "hours_limit", "REAL"),
    # the owner's choices for the device agent inside the container (log level, intervals)
    AddColumn("managed_servers", "agent_settings", "JSON"),
    # one (request, plan step) pair is one task: the key is also a column so the database enforces it
    AddColumn("tasks", "idempotency_key", "VARCHAR"),
    # an MCP server the user added by its address (PAI-PLG-019 5.8)
    AddColumn("integration_connections", "custom_spec", "JSON"),
]


def _ddl_for(ddl: str, dialect: str) -> str:
    """Translate the SQLite spelling used in MIGRATIONS to the dialect's own types."""
    if dialect == "sqlite":
        return ddl
    if dialect == "postgresql":
        return (
            ddl.replace("DEFAULT 0", "DEFAULT FALSE")
            .replace("DEFAULT 1", "DEFAULT TRUE")
            .replace("DATETIME", "TIMESTAMP WITH TIME ZONE")  # = DateTime(timezone=True), what a fresh install makes
            .replace("REAL", "DOUBLE PRECISION")
        )
    raise ValueError(f"no schema upgrade support for dialect {dialect!r}")


def _column_names(sync_conn: Any, table: str) -> set[str]:
    return {x["name"] for x in inspect(sync_conn).get_columns(table)}


async def upgrade_schema(conn: AsyncConnection) -> list[str]:
    """Add every missing column. Returns "table.column" for each one added."""
    dialect = conn.dialect.name
    tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    added: list[str] = []
    for m in MIGRATIONS:
        if m.table not in tables:  # create_all makes it with all columns
            continue
        cols = await conn.run_sync(_column_names, m.table)
        if m.column in cols:
            continue
        # Table names/DDL come from the constant list above, never from input.
        await conn.execute(text(f"ALTER TABLE {m.table} ADD COLUMN {m.column} {_ddl_for(m.ddl, dialect)}"))
        added.append(f"{m.table}.{m.column}")
    if added:
        logger.info("Database upgraded: added columns {}", ", ".join(added))
    await _ensure_task_idempotency_index(conn, tables)
    return added


async def _ensure_task_idempotency_index(conn: AsyncConnection, tables: set[str]) -> None:
    """Fill ``tasks.idempotency_key`` from the stored payloads and make it UNIQUE (idempotent, safe on every start).

    Old rows carry the key only inside ``payload``. Where two rows hold the same key (the race this index prevents),
    the NEWEST keeps it and the older rows get NULL: nothing is deleted, the key stays readable in their payload.
    """
    if "tasks" not in tables:
        return
    rows = (
        await conn.execute(text("SELECT id, payload FROM tasks WHERE idempotency_key IS NULL ORDER BY created_at DESC"))
    ).fetchall()
    taken = {
        r[0]
        for r in (
            await conn.execute(text("SELECT idempotency_key FROM tasks WHERE idempotency_key IS NOT NULL"))
        ).fetchall()
    }
    filled = dropped = 0
    for task_id, payload in rows:
        if isinstance(payload, (str, bytes)):
            try:
                payload = json.loads(payload)
            except ValueError:
                continue
        key = payload.get("idempotency_key") if isinstance(payload, dict) else None
        if not key:
            continue
        if key in taken:
            dropped += 1
            continue
        taken.add(key)
        await conn.execute(text("UPDATE tasks SET idempotency_key = :k WHERE id = :i"), {"k": key, "i": task_id})
        filled += 1
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_tasks_idempotency_key ON tasks (idempotency_key)"))
    if filled or dropped:
        logger.info("tasks.idempotency_key backfilled for {} task(s); {} older duplicate(s) left NULL", filled, dropped)


upgrade_sqlite_schema = upgrade_schema  # old name

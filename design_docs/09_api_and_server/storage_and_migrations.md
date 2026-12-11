# Storage and Migrations

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-004 |
| Title | Main database: engine, ORM models, repositories, schema upgrades, SQLite to PostgreSQL copy |
| Module | [09 API and server](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially implemented: SQLite path Verified; PostgreSQL path not run (no server, `asyncpg` not installed in the venv); migrations are add-column only |
| Owner | API / server |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [app_factory_and_lifespan.md](app_factory_and_lifespan.md), [user_accounts_and_settings.md](user_accounts_and_settings.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/storage/database.py`, `models.py`, `migrations.py`, `sqlite_to_postgres.py`, `repositories/*.py`, `src/pai/config/models/database.py` |

## 2. Problem Statement

One async database layer for all PAI state that works on PostgreSQL (default) and SQLite (dev), upgradable without a migration framework.

## 3. Current Implementation

### 3.1 `Database`
- `create_database(config)`: scheme must be `sqlite` or `postgresql`; PostgreSQL requires `+asyncpg`, else `ValueError`. Engine args: `pool_pre_ping=True`; `pool_size` from config only for non-SQLite. `async_sessionmaker(expire_on_commit=False, autoflush=False)`.
- SQLite pragmas on connect: `journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL` (tested: `tests/storage/test_database_sqlite_pragmas.py`). **`PRAGMA foreign_keys` is never set** (grep over `src/` and `tests/`), so on SQLite the `ondelete="CASCADE"/"SET NULL"` foreign keys (`models.py` lines 37, 179, 252, 308, 624, 641: chat_sessions, devices, user_plugins, schedules, device_enrollments, managed_servers) are not enforced; on PostgreSQL they are.
- Sessions: `session()` async context manager (commit on success, rollback on exception, traced `db.session`; used by `get_db`), `factory()` (a bare `AsyncSession`, caller commits), `sessionmaker` property (for services that open their own sessions: `TaskRepository`, `ChatRepository`, scheduler...). Several managers take `database.factory` where a factory callable is expected; the docstring warns against passing it as a sessionmaker.
- `initialize()`: import models, `Base.metadata.create_all`, then `upgrade_schema`. Runs on every start (lifespan step 2). `health()` for the admin Database card: reachable, latency, version, size, connections, pool, password stripped from errors.

### 3.2 Models (`models.py`, 18 tables)
`users`, `devices`, `trusted_devices`, `user_plugins`, `plugin_audit`, `device_plugins`, `plugin_operations`, `device_enrollments`, `chat_sessions`, `chat_messages`, `tasks`, `schedules`, `prompt_renders`, `consent_grants`, `agent_runs`, `watches`, `managed_servers`, `notes`. Foreign keys to `users.id` exist only on `chat_sessions` (line 37), `devices` (179, SET NULL), `user_plugins` (252), `schedules` (308), `device_enrollments` (624) and `managed_servers` (641). Tasks, consent grants, plugin operations, agent runs, watches, notes, plugin audit and prompt renders hold a plain `user_id` string with no FK.

### 3.3 Schema upgrades (`migrations.py`)
A list of `AddColumn(table, column, ddl)`; for each, if the table exists and the column is missing, `ALTER TABLE ... ADD COLUMN` (DDL written in SQLite spelling and translated for PostgreSQL: `DEFAULT 0` -> `DEFAULT FALSE`, `DATETIME` -> `TIMESTAMP`, `REAL` -> `DOUBLE PRECISION`). 29 entries (schedules consent/last-run, device_plugins permissions/config, notes links, users profile/usage limit, devices remote/log/terminal switches, managed_servers quota/agent settings). Idempotent; returns the added names. No version table, no down-migrations, no column type changes, drops, renames, index or constraint changes (those need a manual step or a new mechanism). A translated `DATETIME` -> `TIMESTAMP` is timezone-naive while `create_all` makes `DateTime(timezone=True)` columns as `TIMESTAMP WITH TIME ZONE` on PostgreSQL: a column added by migration on an old PostgreSQL database would differ from a fresh install (needs verification; only relevant to databases that predate those columns).
Tested: `test_database_backends.py::test_upgrade_adds_missing_column_once`, `test_postgres_ddl_translation`.

### 3.4 Repositories
`BaseRepository` (holds a session), `UserRepository`, `UserPluginRepository`, `DeviceRepository`, `DevicePluginRepository`, `ChatRepository`, `ScheduleRepository`, `TaskRepository` (the last three are imported directly; `repositories/__init__.py` exports five). Per-user filtering is done in repository methods (e.g. `ChatRepository.get_session_with_messages(session_id, user_id)`); not audited line by line. `UserRepository.create(user_id)` makes a `UserModel` with no email/password (both NOT NULL) and would fail on flush: apparently unused (`create_with_credentials` is the real path).

### 3.5 SQLite -> PostgreSQL copy (`sqlite_to_postgres.py`, script `pai-migrate-sqlite-to-postgres`)
Reads a SQLite file, creates the schema, copies every table in FK order in ONE transaction, converts naive datetimes to UTC-aware, skips tables and columns absent in the source, refuses non-empty target tables without `--force` (which empties them), resets integer-PK sequences via `setval`, verifies row counts before commit. SQL is built with f-strings from `Base.metadata` names only (no user input). Only `_fix` has a test (`test_copy_makes_naive_datetimes_utc`); the whole flow is untested.

### 3.6 Other databases
Memory stores (`long_term.db`, `episodic.db`) stay SQLite and are outside this module (see [../05_memory_and_context/README.md](../05_memory_and_context/README.md)).

## 4. Status with evidence

- CLAUDE.md "PostgreSQL default in config.yaml": `config/config.yaml` database section and `create_database` confirmed (read; not exercised against a server).
- CLAUDE.md "Schema: create_all + upgrade_schema, SQLite or PostgreSQL": confirmed (`database.py:100-106`).
- `pytest tests/storage`: 9 of 10 pass; the failing test needs `asyncpg` (module missing in the venv although declared in `pyproject.toml:27`).

## 5. Known Limitations

- No FK enforcement on SQLite; deleting a user leaves rows in all tables without FK (see [authorization_review.md](authorization_review.md) F5). Admin delete cascades only devices and user_plugins in code (`routes/system.py:444-490`); chat sessions are cascaded by FK on PostgreSQL only.
- Migration system is add-column only; no way to record applied versions.
- One shared long-lived `AsyncSession` in the context for "app session" use; concurrent use of one AsyncSession is unsafe (who uses it was not traced; needs verification).
- Copy script is single-shot and untested end to end.

## 6. Tests

`tests/storage/test_database_backends.py` (10), `test_database_sqlite_pragmas.py` (1). Plus every `tests/server` test uses an in-memory/temporary SQLite database through the real app.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial audit document | Design documentation pass |

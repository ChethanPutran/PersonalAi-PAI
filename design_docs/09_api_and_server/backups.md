# Backups

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-008 |
| Title | Backups: scheduled archives of what PAI owns, restore from the command line |
| Module | [09 API and server](README.md) |
| Status | Approved |
| Implementation status | Implemented and tested (backend, admin page, restore CLI) |
| Owner | API / server |
| Created / Updated | 2026-12-17 / 2026-12-17 |
| Version | 1.0 |
| Related Documents | [Storage and migrations](storage_and_migrations.md), [Admin panel](admin_panel.md), [UI redesign](../13_frontend/ui_redesign.md) |
| Related ADRs | none |
| Implementation References | `src/pai/backups/` (`archive.py`, `service.py`, `restore.py`, `locations.py`, `models.py`), `src/pai/config/models/backups.py`, `src/pai/api/routes/backups.py`, `static/js/views/backups.js`, `static/js/backups_model.js`, `static/css/quiet_backups.css`, `tests/backups/test_backups.py`, `tests/admin/test_backups_api.py`, `tests/admin/js/backups_model.test.mjs` |

## 2. Problem Statement

PAI keeps the user's accounts, plans, schedules, grants and chat history in the main database, memory in two SQLite files,
admin settings in `config/overrides.yaml` and uploaded documents and notes as files. Nothing copied them: a lost volume lost
everything. The quiet admin board (AdminBackups) had a Backups page with no backend behind it (ISS-0369).

## 3. Goals and Non-Goals

Goals: one self-checking archive of everything PAI owns, on a schedule and on demand; keep the last N; list, download and
delete them from the admin panel; restore them safely.

Non-goals: restoring from the web page (a running server would be writing to the database being replaced, and one click
would wipe every account), secrets (`.env` is never read), the vector store and knowledge graph (they are rebuilt from the
stored data), off-site copies (download the archive or copy the folder), server updates (the board's third card).

## 4. Current Implementation

**Archive** (`<storage.data_directory>/backups/<YYYYMMDDTHHMMSSZ>.tar.gz`, or `backups.directory`; folder 0700, files 0600):

| Member | Content |
|---|---|
| `manifest.json` (first) | format version, PAI version, database backend, schema (every table's columns and types), row count per table, sha256 and size of every member |
| `db/<table>.jsonl` | every row of every table, one JSON object per line, values encoded by column type (dates ISO, bytes base64, decimals as text); read through SQLAlchemy, so it works the same on PostgreSQL and SQLite (no `pg_dump`: it is not in the backend image) |
| `memory/long_term.db`, `memory/episodic.db` | copied with the SQLite online backup API (consistent while the server writes) |
| `settings/overrides.yaml` | the admin panel's saved settings |
| `files/documents/...`, `files/notes/...` | uploaded documents and file-stored notes, when `backups.include_files` |

A name that looks like a secret (`.env`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, SSH keys, `device_token`) is never added. A
backup is staged in `.staging-<id>`, written as `.tmp` and renamed, so a half-written archive never looks finished.

**Service** (`BackupService`, on the app context, started in the lifespan): one run at a time (a second is 409); records in
`index.json` with status, trigger, who started it, size, parts and error; a run still `running` at start-up becomes
`failed`. Retention keeps `keep_last` successful archives and the last 20 failed records. Schedule: `backups.enabled`,
`schedule` daily|weekly, `at` HH:MM UTC, `weekday`; a loop checks every 30 s and catches up a missed slot from the last 6
hours. It refreshes a `.server-running` marker that the restore tool reads.

**Routes** (`/api/v1/admin/backups`, admin only, mounted with the admin panel):

| Route | What it does |
|---|---|
| `GET /admin/backups` | Records, schedule, next run, whether one is running, the folder and the restore command |
| `POST /admin/backups` | Back up now (audited `backup_create`) |
| `GET /admin/backups/{id}/download` | The archive (audited `backup_download`); the id must match the archive pattern, never a path |
| `DELETE /admin/backups/{id}` | Deletes archive and record (audited `backup_delete`) |
| `PUT /admin/backups/schedule` | Saves `enabled`/`schedule`/`at`/`weekday`/`keep_last`/`include_files` to `overrides.yaml` and applies them live (audited `backup_schedule`); `backups` is also a reloadable Settings group |

**Admin page** (Manage -> Backups; quiet look `quiet_backups.css` after `quiet.css`, plain HUD layout in `views.css`):
Last backup card with "Back up now", Schedule card (off/daily/weekly, keep, include files, next run), Restore card with the
instructions and command (no restore button), then the table: when, includes, size, status, Download, Delete.

**Restore** (`pai-restore-backup <archive> [--force]`, also `python -m pai.backups.restore`): refuses while the marker is
younger than 3 minutes (backend running); verifies the archive first (every member listed, no extra member, sizes and
sha256 match, regular files only, safe relative paths); restores every table in ONE transaction into an empty database
(refused if any table has rows, unless `--force`, which deletes them first in the same transaction), in dependency order,
resets PostgreSQL sequences and checks the row counts; then puts the memory files, overrides and files back, keeping any
existing file as `<name>.pre-restore-<stamp>`. A backup from SQLite restores into PostgreSQL and the other way round.

## 5. Security

Admin only; downloads and deletes take an id, never a path; every change and download is audited; archives are 0600 in a
0700 folder; secrets are never read; restore is never reachable over HTTP and verifies before it writes anything. An
archive holds every user's data (password hashes included): treat downloaded copies as sensitive.

## 6. Known Limitations

- Archives are not encrypted (`SECURITY__ENCRYPTION_KEY` is still reserved); keep them on trusted storage.
- The database export reads table by table, not in one snapshot transaction: a write during the backup can land in one
  table and not another. Schedule it at a quiet hour.
- The vector store (ChromaDB) and knowledge graph (Neo4j) are not included.
- Restore puts files back but does not delete files that were not in the archive.

## 7. Implementation Status and Verification

Tests: `.venv/bin/python -m pytest tests/backups tests/admin/test_backups_api.py -q` (round trip backup -> restore on
SQLite, refusals with and without `--force`, running-server guard, damaged and hostile archives, retention, one run at a
time, schedule slots, admin-only routes, audit, download by id only, no secrets in the archive, schedule saved and applied
live); `tests/storage/test_postgres_container.py` (a SQLite export restored into a throwaway PostgreSQL 16 container,
id sequences moved past the restored rows; skipped without Docker); `node --test tests/admin/js/backups_model.test.mjs`.
Not verified: a full `pai-restore-backup` run against the compose stack's `pai-database`.

## 8. Change History

| Date | Change |
|---|---|
| 2026-12-17 | First version: archives, schedule, admin page, restore CLI (closes ISS-0369) |

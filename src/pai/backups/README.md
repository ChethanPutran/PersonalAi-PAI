# pai.backups: server backups (PAI-API-008)

What the admin Backups page (`/admin/backups`) and `pai-restore-backup` use. Design:
`design_docs/09_api_and_server/backups.md`.

| Module | What it does |
|---|---|
| `models.py` | `Manifest`, `BackupRecord`, `BackupList`, `ScheduleChange`; `BackupStatus`, `BackupTrigger`, `BackupPart` |
| `archive.py` | Exports the main database (every ORM table, JSONL, through SQLAlchemy), copies the SQLite memory stores with the online backup API, stages `overrides.yaml` and the document/note folders, packs one `.tar.gz` with `manifest.json` first and a sha256 per member; `verify_archive` checks (and extracts) one |
| `locations.py` | Where each part lives, from the loaded `Config` (shared by backup and restore) |
| `service.py` | `BackupService`: "Back up now", the daily/weekly schedule (UTC), `keep_last`, `index.json`, the `.server-running` marker |
| `restore.py` | `pai-restore-backup <archive> [--force]`: refuses while the server runs, checks every checksum, restores the database in one transaction, then the files (old ones kept as `*.pre-restore-<time>`) |

Never in an archive: the `.env` file (it is not read) and any file whose name looks like a secret (`.env*`,
`*.pem`, `*.key`, `device_token`...). Archives still hold accounts (password hashes), chats and notes: they are written
0600 in a 0700 folder and every download is audited.

Restore from the web panel is deliberately missing. Tests: `.venv/bin/python -m pytest tests/backups -q`.

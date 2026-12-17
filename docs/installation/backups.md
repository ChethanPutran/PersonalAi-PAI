# Backups and restore

PAI backs up what it owns into one `.tar.gz` (design: `design_docs/09_api_and_server/backups.md`, PAI-API-008): every
table of the main database (PostgreSQL or SQLite), the memory files `long_term.db` and `episodic.db`,
`config/overrides.yaml` and, when "Include files" is on, uploaded documents and file-stored notes. `.env` and other
secrets are never included. An archive still holds every account's data: keep downloaded copies private.

## Making backups

Admin panel -> Backups: "Back up now", or set a daily/weekly schedule (UTC) and how many to keep. The same settings are
the `backups:` block in `config/config.yaml`. Archives are written to `<storage.data_directory>/backups` (inside the
backend's data volume) unless `backups.directory` says otherwise. Download one to keep a copy off the server.

## Restoring

Restore is not offered in the web page. From the machine running the stack:

```bash
docker compose stop pai-backend
# put the archive in the backups folder of the data volume if it is not there already, then:
docker compose run --rm --no-deps pai-backend python -m pai.backups.restore /app/data/backups/<file>.tar.gz
docker compose start pai-backend
```

The admin page shows the exact command with your backups folder. Without Docker: stop the server, then
`.venv/bin/pai-restore-backup <file>.tar.gz`.

- The tool refuses while the backend looks alive (it refreshes a marker every 30 s; wait 3 minutes after a crash).
- It checks every file's checksum before writing anything; a damaged or altered archive is refused.
- The database must be empty (a fresh `pai-database` volume). `--force` deletes the current rows first, in the same
  transaction as the restore, so a failure leaves the database as it was.
- Memory files, settings and uploads are put back; any file they replace is kept next to it as `*.pre-restore-<time>`.
- A backup taken on SQLite can be restored into PostgreSQL and the other way round.

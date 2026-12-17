"""Restore a PAI backup archive: ``pai-restore-backup <archive> [--force]`` (PAI-API-008).

Run it with the backend STOPPED (inside the backend image, so it reaches the database and the data folder):

    docker compose stop pai-backend
    docker compose run --rm --no-deps pai-backend pai-restore-backup /app/data/backups/pai-backup-<time>.tar.gz

It refuses while the server's ``.server-running`` file in the backups folder is recent. Every member is checked
against the manifest's sha256 first; nothing is written if one does not match. Then:

1. The main database is filled in ONE transaction (all or nothing): the schema is created, every table is copied in
   foreign-key order, PostgreSQL id sequences are moved past the copied ids and the row counts are checked. A
   database that already holds rows is refused unless ``--force``, which empties it first.
2. Memory stores, ``overrides.yaml`` and the document/note folders are put back. An existing one is refused unless
   ``--force``, which keeps it next to the restored copy as ``<name>.pre-restore-<time>``.

The web admin panel never restores: replacing every account and setting from a browser is too easy to do by mistake.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import DateTime, Integer, func, select
from sqlalchemy.ext.asyncio import create_async_engine

from pai.backups.archive import ArchiveError, decode_value, verify_archive
from pai.backups.locations import Locations, resolve_locations
from pai.backups.models import Manifest
from pai.backups.service import RUNNING_MARKER

BATCH = 500
RUNNING_FRESH = timedelta(minutes=3)  # the server rewrites the marker every 30 s


class RestoreError(Exception):
    """The restore was refused or failed; nothing (or only the database, said in the message) was changed."""


def server_running(locations: Locations, now: datetime | None = None) -> bool:
    """True while the backend's marker in the backups folder is fresh."""
    marker = locations.backups_dir / RUNNING_MARKER
    if not marker.is_file():
        return False
    age = (now or datetime.now(UTC)) - datetime.fromtimestamp(marker.stat().st_mtime, UTC)
    return age < RUNNING_FRESH


def _aware(value: Any, column: Any) -> Any:
    if isinstance(column.type, DateTime) and isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


async def restore_database(manifest: Manifest, extracted: Path, url: str, *, force: bool) -> dict[str, int]:
    """Copy every exported table into the database at ``url`` in one transaction; returns {table: rows}."""
    from pai.storage import models  # noqa: F401  (registers the tables on Base.metadata)
    from pai.storage.database import Base

    exported = {t.name: t for t in manifest.tables}
    engine = create_async_engine(url)
    postgres = engine.dialect.name == "postgresql"
    copied: dict[str, int] = {}
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            tables = list(Base.metadata.sorted_tables)
            if force:
                for t in reversed(tables):
                    await conn.execute(t.delete())
            else:
                for t in tables:
                    if (await conn.execute(select(func.count()).select_from(t))).scalar_one():
                        raise RestoreError(
                            f"the database already has rows (table {t.name!r}); use --force to replace them"
                        )
            for t in tables:
                exp = exported.get(t.name)
                if exp is None:
                    continue  # a table added after the backup was made: left empty
                types = {c.name: c.type for c in exp.columns}
                known = {c.name for c in t.columns}
                batch: list[dict[str, Any]] = []
                n = 0
                with (extracted / exp.member).open(encoding="utf-8") as fh:
                    for line in fh:
                        raw = json.loads(line)
                        row = {
                            k: _aware(decode_value(v, types.get(k, "")), t.columns[k])
                            for k, v in raw.items()
                            if k in known  # a column dropped since the backup is ignored
                        }
                        batch.append(row)
                        if len(batch) >= BATCH:
                            await conn.execute(t.insert(), batch)
                            n += len(batch)
                            batch = []
                if batch:
                    await conn.execute(t.insert(), batch)
                    n += len(batch)
                if n != exp.rows:
                    raise RestoreError(f"{t.name}: the archive says {exp.rows} rows but {n} were read")
                copied[t.name] = n
            if postgres:  # the copied ids bypassed the sequences: point each past the largest id
                for t in tables:
                    pk = list(t.primary_key.columns)
                    if len(pk) == 1 and isinstance(pk[0].type, Integer):
                        # Built from SQLAlchemy expressions: table and column names are bound values, never pasted SQL.
                        seq = (
                            await conn.execute(select(func.pg_get_serial_sequence(t.name, pk[0].name)))
                        ).scalar_one_or_none()
                        if seq is None:
                            continue
                        top = (await conn.execute(select(func.max(pk[0])))).scalar_one_or_none()
                        await conn.execute(select(func.setval(seq, top if top is not None else 1, top is not None)))
            for t in tables:
                if t.name in copied:
                    have = (await conn.execute(select(func.count()).select_from(t))).scalar_one()
                    if have != copied[t.name]:
                        raise RestoreError(f"{t.name}: copied {copied[t.name]} rows but the database has {have}")
    finally:
        await engine.dispose()
    return copied


def _plan_files(extracted: Path, locations: Locations) -> list[tuple[Path, Path]]:
    """(source in the extracted archive, target on this server) for every non-database part."""
    plan: list[tuple[Path, Path]] = []
    for name, target in locations.memory_dbs.items():
        src = extracted / "memory" / f"{name}.db"
        if src.is_file():
            plan.append((src, target))
    src = extracted / "settings" / "overrides.yaml"
    if src.is_file() and locations.overrides_file is not None:
        plan.append((src, locations.overrides_file))
    for name, target in locations.file_dirs.items():
        src = extracted / "files" / name
        if src.is_dir():
            plan.append((src, target))
    return plan


def _occupied(target: Path) -> bool:
    return target.is_file() or (target.is_dir() and any(target.iterdir()))


def _put_back(plan: list[tuple[Path, Path]], stamp: str) -> list[str]:
    done: list[str] = []
    for src, target in plan:
        if target.exists() and _occupied(target):
            keep = target.with_name(f"{target.name}.pre-restore-{stamp}")
            target.rename(keep)
            done.append(f"kept the old {target} as {keep.name}")
        elif target.is_dir():
            target.rmdir()  # an empty folder
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, target)
        else:
            shutil.copy2(src, target)
        done.append(f"restored {target}")
    return done


async def restore(
    archive: Path,
    config: Any,
    overrides_file: str | Path | None,
    *,
    force: bool,
    locations: Locations | None = None,
) -> list[str]:
    """Check, then restore everything; returns what was done, line by line. Raises RestoreError. ``locations``
    defaults to where ``config`` places each part."""
    locations = locations or resolve_locations(config, overrides_file)
    if server_running(locations):
        raise RestoreError(
            "the PAI backend looks like it is running (its marker in "
            f"{locations.backups_dir} is fresh): stop it first, then run the restore again"
        )
    with tempfile.TemporaryDirectory(prefix="pai-restore-") as tmp:
        extracted = Path(tmp)
        try:
            manifest = verify_archive(archive, extract_to=extracted)
        except ArchiveError as exc:
            raise RestoreError(str(exc)) from exc
        plan = _plan_files(extracted, locations)
        if not force:
            busy = [str(target) for _, target in plan if _occupied(target)]
            if busy:
                raise RestoreError(f"{busy[0]} already exists; use --force to replace it (the old one is kept)")
        counts = await restore_database(manifest, extracted, config.database.url, force=force)
        lines = [f"database: {sum(counts.values())} rows in {len(counts)} tables"]
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        try:
            lines += _put_back(plan, stamp)
        except OSError as exc:
            raise RestoreError(
                f"the database was restored, but putting back the files failed: {exc}. Fix it and run again with --force"
            ) from exc
    return lines


def main(argv: list[str] | None = None) -> int:
    """Command line entry point (``pai-restore-backup``)."""
    ap = argparse.ArgumentParser(description="Restore a PAI backup archive (with the backend stopped).")
    ap.add_argument("archive", type=Path, help="pai-backup-<time>.tar.gz")
    ap.add_argument("--force", action="store_true", help="replace an existing database and files (old files are kept)")
    a = ap.parse_args(argv)

    from pai.config import load_config
    from pai.config.paths import OVERRIDES_FILE

    if not a.archive.is_file():
        sys.stderr.write(f"no such archive: {a.archive}\n")
        return 2
    try:
        lines = asyncio.run(restore(a.archive, load_config(), OVERRIDES_FILE, force=a.force))
    except RestoreError as exc:
        logger.error("restore refused: {}", exc)
        sys.stderr.write(f"restore refused: {exc}\n")
        return 1
    sys.stdout.write("".join(f"{line}\n" for line in lines) + "done: start the backend again\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

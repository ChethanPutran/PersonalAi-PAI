"""One-time copy of the main PAI database from SQLite into PostgreSQL.

    python -m pai.storage.sqlite_to_postgres --source data/pai.db [--target <postgres url>] [--force]

Run it inside the backend container (it reaches `pai-database` there) with the backend stopped, so no row
is written to the SQLite file while it is copied. The target comes from the loaded config (`database.url` +
`DATABASE__PASSWORD`) unless `--target` is given. It creates the schema, copies every table in foreign-key
order in ONE transaction (all or nothing), resets the id sequences and checks the row counts. The SQLite file
is only read. A target that already holds rows is refused unless `--force` (which empties it first).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, Integer, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

BATCH = 500


def _fix(row: dict[str, Any], table: Any) -> dict[str, Any]:
    """SQLite returns naive datetimes (we stored UTC); PostgreSQL's timestamptz wants an aware one."""
    for col in table.columns:
        v = row.get(col.name)
        if isinstance(col.type, DateTime) and isinstance(v, datetime) and v.tzinfo is None:
            row[col.name] = v.replace(tzinfo=UTC)
    return row


async def _source_columns(conn: AsyncConnection) -> dict[str, set[str]]:
    def read(c: Any) -> dict[str, set[str]]:
        i = inspect(c)
        return {t: {x["name"] for x in i.get_columns(t)} for t in i.get_table_names()}

    return await conn.run_sync(read)


async def copy_sqlite_to_postgres(source_path: Path, target_url: str, *, force: bool = False) -> dict[str, int]:
    """Copy every table; returns {table: rows copied}. Raises (and rolls back) on any problem."""
    from pai.storage import models  # noqa: F401  (registers the tables on Base.metadata)
    from pai.storage.database import Base

    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite file not found: {source_path}")
    if make_url(target_url).get_backend_name() != "postgresql":
        raise ValueError("target must be a postgresql+asyncpg:// URL")

    src = create_async_engine(f"sqlite+aiosqlite:///{source_path}")
    dst = create_async_engine(target_url)
    copied: dict[str, int] = {}
    try:
        async with dst.begin() as d, src.connect() as s:
            await d.run_sync(Base.metadata.create_all)
            have = await _source_columns(s)
            tables = list(Base.metadata.sorted_tables)

            if not force:
                for t in tables:
                    if (await d.execute(select(func.count()).select_from(t))).scalar_one():
                        raise RuntimeError(
                            f"target table {t.name!r} already has rows; use --force to empty the target first"
                        )
            else:
                for t in reversed(tables):
                    await d.execute(t.delete())

            for t in tables:
                cols = have.get(t.name)
                if cols is None:
                    continue  # table never existed in the old file
                use = [c for c in t.columns if c.name in cols]  # a column added since is left to its default
                rows = (await s.execute(select(*use))).mappings().all()
                for i in range(0, len(rows), BATCH):
                    await d.execute(t.insert(), [_fix(dict(r), t) for r in rows[i : i + BATCH]])
                copied[t.name] = len(rows)

            # The copied ids bypassed the sequences: point each one past the largest id.
            for t in tables:
                pk = list(t.primary_key.columns)
                if len(pk) == 1 and isinstance(pk[0].type, Integer):
                    await d.execute(
                        text(
                            f"SELECT setval(pg_get_serial_sequence('{t.name}', '{pk[0].name}'), "
                            f"COALESCE((SELECT MAX({pk[0].name}) FROM {t.name}), 1), "
                            f"(SELECT MAX({pk[0].name}) FROM {t.name}) IS NOT NULL) "
                            f"WHERE pg_get_serial_sequence('{t.name}', '{pk[0].name}') IS NOT NULL"
                        )
                    )

            for t in tables:  # verify before the commit
                if t.name in copied:
                    n = (await d.execute(select(func.count()).select_from(t))).scalar_one()
                    if n != copied[t.name]:
                        raise RuntimeError(f"{t.name}: copied {copied[t.name]} rows but the target has {n}")
    finally:
        await src.dispose()
        await dst.dispose()
    return copied


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--source", required=True, type=Path, help="the SQLite file (e.g. data/pai.db)")
    ap.add_argument("--target", help="postgresql+asyncpg://... (default: database.url from the config)")
    ap.add_argument("--force", action="store_true", help="empty the target tables first")
    a = ap.parse_args(argv)

    target = a.target
    if not target:
        from pai.config import load_config

        target = load_config().database.url
    counts = asyncio.run(copy_sqlite_to_postgres(a.source, target, force=a.force))
    for name, n in counts.items():
        print(f"{name:28} {n:>7}")
    print(f"done: {sum(counts.values())} rows in {len(counts)} tables")
    return 0


if __name__ == "__main__":
    sys.exit(main())

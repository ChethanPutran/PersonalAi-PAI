"""Building and checking backup archives (PAI-API-008).

An archive is one ``.tar.gz`` holding ``manifest.json`` first, then:

- ``db/<table>.jsonl``: every row of every table of the main database, one JSON object per line. The export goes
  through SQLAlchemy, so the same archive restores into SQLite or PostgreSQL. Values that JSON cannot hold are
  written as text (datetimes ISO 8601, bytes base64, decimals as strings) and turned back by column type on restore.
- ``memory/<name>.db``: the SQLite memory stores, copied with SQLite's online backup API (consistent while in use).
- ``settings/overrides.yaml``: what the admin panel saved.
- ``files/documents/...``, ``files/notes/...``: uploaded documents and note files, when asked for.

Every member has its size and sha256 in the manifest; ``verify_archive`` refuses an archive with a missing, extra,
changed, linked or oddly named member. Secrets are never added: the ``.env`` file is not read, and a file whose name
looks like a secret (``.env*``, keys, tokens) is skipped even inside the folders that are copied.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sqlite3
import tarfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from loguru import logger
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncEngine

from pai.backups.models import (
    MANIFEST_NAME,
    BackupPart,
    ColumnInfo,
    FileEntry,
    Manifest,
    TableExport,
)

CHUNK = 1 << 20
EXPORT_BATCH = 1000
# Names that are never copied, wherever they are (a stray key file in an uploads folder included).
SECRET_NAME_PARTS = (".env", "id_rsa", "id_ed25519", "device_token")
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
MEMBER_ROOTS = ("db", "memory", "settings", "files")
MIN_MEMBER_PARTS = 2  # a root folder and a file name


class ArchiveError(Exception):
    """The archive cannot be built or does not pass its checks."""


def is_secret_name(name: str) -> bool:
    """True for a file name that may hold a secret and is never put in a backup."""
    low = name.lower()
    return any(p in low for p in SECRET_NAME_PARTS) or low.endswith(SECRET_SUFFIXES)


def safe_member(name: str) -> bool:
    """A member name the archive may hold: relative, no ``..``, under one of the known roots, or the manifest."""
    if name == MANIFEST_NAME:
        return True
    if not name or name.startswith("/") or "\\" in name:
        return False
    parts = PurePosixPath(name).parts
    return len(parts) >= MIN_MEMBER_PARTS and parts[0] in MEMBER_ROOTS and all(p not in ("", ".", "..") for p in parts)


def sha256_file(path: Path) -> str:
    """Hex sha256 of a file, read in chunks."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def encode_value(value: Any) -> Any:
    """A column value as JSON (see the module docstring); JSON-native values pass through."""
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, bytes | bytearray | memoryview):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Decimal | UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value


def decode_value(value: Any, type_name: str) -> Any:
    """Turn an exported value back by its column type (the inverse of ``encode_value``)."""
    if value is None:
        return None
    if type_name in ("DateTime", "TIMESTAMP") and isinstance(value, str):
        return datetime.fromisoformat(value)
    if type_name == "Date" and isinstance(value, str):
        return date.fromisoformat(value)
    if type_name == "Time" and isinstance(value, str):
        return time.fromisoformat(value)
    if type_name in ("LargeBinary", "BLOB", "BINARY", "VARBINARY") and isinstance(value, str):
        return base64.b64decode(value)
    if type_name in ("Numeric", "DECIMAL") and isinstance(value, str):
        return Decimal(value)
    if type_name in ("Uuid", "UUID") and isinstance(value, str):
        return UUID(value)
    return value


@dataclass
class Sources:
    """What to put in an archive: where each part lives on this server."""

    engine: AsyncEngine
    database_backend: str
    memory_dbs: dict[str, Path] = field(default_factory=dict)  # name -> SQLite file
    overrides_file: Path | None = None
    file_dirs: dict[str, Path] = field(default_factory=dict)  # name under files/ -> folder
    include_files: bool = True


@dataclass
class BuildResult:
    """What ``build_archive`` wrote."""

    manifest: Manifest
    size: int
    sha256: str


async def export_database(engine: AsyncEngine, out_dir: Path) -> list[TableExport]:
    """Write every table of the ORM metadata that exists in the database as ``db/<table>.jsonl``."""
    from pai.storage import models  # noqa: F401  (registers the tables on Base.metadata)
    from pai.storage.database import Base

    db_dir = out_dir / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    tables: list[TableExport] = []
    async with engine.connect() as conn:
        present: dict[str, set[str]] = await conn.run_sync(
            lambda c: {t: {col["name"] for col in inspect(c).get_columns(t)} for t in inspect(c).get_table_names()}
        )
        for table in Base.metadata.sorted_tables:
            cols = present.get(table.name)
            if cols is None:
                continue  # not created yet on this server
            use = [c for c in table.columns if c.name in cols]
            member = f"db/{table.name}.jsonl"
            n = 0
            with (out_dir / member).open("w", encoding="utf-8") as fh:
                result = await conn.stream(select(*use).execution_options(yield_per=EXPORT_BATCH))
                async for row in result.mappings():
                    fh.write(json.dumps({k: encode_value(v) for k, v in row.items()}, ensure_ascii=False))
                    fh.write("\n")
                    n += 1
            tables.append(
                TableExport(
                    name=table.name,
                    member=member,
                    rows=n,
                    columns=[ColumnInfo(name=c.name, type=type(c.type).__name__) for c in use],
                )
            )
    return tables


def copy_sqlite(source: Path, target: Path) -> None:
    """Consistent copy of a SQLite database that may be in use (SQLite's online backup API)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _copy_tree(source: Path, target: Path) -> int:
    """Copy regular files of a folder (no links, no secret-looking names); returns how many were copied."""
    n = 0
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(source)
        if any(is_secret_name(part) for part in rel.parts):
            logger.info("backup: skipped {} (a secret-looking name)", rel)
            continue
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        n += 1
    return n


def stage_files(sources: Sources, out_dir: Path) -> list[BackupPart]:
    """Copy the memory stores, settings and (when asked) files into the staging folder; returns the parts added."""
    parts: list[BackupPart] = []
    for name, db in sources.memory_dbs.items():
        if db.is_file():
            copy_sqlite(db, out_dir / "memory" / f"{name}.db")
            if BackupPart.MEMORY not in parts:
                parts.append(BackupPart.MEMORY)
    if sources.overrides_file is not None and sources.overrides_file.is_file():
        (out_dir / "settings").mkdir(parents=True, exist_ok=True)
        shutil.copy2(sources.overrides_file, out_dir / "settings" / "overrides.yaml")
        parts.append(BackupPart.SETTINGS)
    if sources.include_files:
        copied = 0
        for name, folder in sources.file_dirs.items():
            if folder.is_dir():
                copied += _copy_tree(folder, out_dir / "files" / name)
        if copied:
            parts.append(BackupPart.FILES)
    return parts


def _members(out_dir: Path) -> Iterable[Path]:
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != MANIFEST_NAME:
            yield path


def pack(out_dir: Path, manifest: Manifest, archive: Path) -> BuildResult:
    """Checksum every staged file into the manifest and write the ``.tar.gz`` (manifest first)."""
    manifest.files = [
        FileEntry(member=p.relative_to(out_dir).as_posix(), size=p.stat().st_size, sha256=sha256_file(p))
        for p in _members(out_dir)
    ]
    (out_dir / MANIFEST_NAME).write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(out_dir / MANIFEST_NAME, arcname=MANIFEST_NAME)
        for entry in manifest.files:
            tar.add(out_dir / entry.member, arcname=entry.member)
    archive.chmod(0o600)  # users, password hashes and notes are inside: owner only
    return BuildResult(manifest=manifest, size=archive.stat().st_size, sha256=sha256_file(archive))


def verify_archive(archive: Path, extract_to: Path | None = None) -> Manifest:
    """Check every member against the manifest (and extract them when ``extract_to`` is given). Raises ArchiveError."""
    try:
        tar = tarfile.open(archive, "r:gz")
    except (OSError, tarfile.TarError) as exc:
        raise ArchiveError(f"not a readable backup archive: {exc}") from exc
    with tar:
        members = tar.getmembers()
        if not members or members[0].name != MANIFEST_NAME:
            raise ArchiveError("the archive does not start with manifest.json")
        fh = tar.extractfile(members[0])
        if fh is None:
            raise ArchiveError("manifest.json is not a regular file")
        try:
            manifest = Manifest.model_validate_json(fh.read())
        except ValueError as exc:
            raise ArchiveError(f"manifest.json is not valid: {exc}") from exc
        expected = {e.member: e for e in manifest.files}
        seen: set[str] = set()
        for m in members[1:]:
            if not m.isfile() or not safe_member(m.name) or m.name not in expected or m.name in seen:
                raise ArchiveError(f"unexpected member in the archive: {m.name!r}")
            seen.add(m.name)
            data = tar.extractfile(m)
            if data is None:
                raise ArchiveError(f"cannot read {m.name!r}")
            h = hashlib.sha256()
            size = 0
            out = None
            if extract_to is not None:
                dest = extract_to / m.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                out = dest.open("wb")
            try:
                while chunk := data.read(CHUNK):
                    h.update(chunk)
                    size += len(chunk)
                    if out is not None:
                        out.write(chunk)
            finally:
                if out is not None:
                    out.close()
            want = expected[m.name]
            if h.hexdigest() != want.sha256 or size != want.size:
                raise ArchiveError(f"{m.name!r} does not match its checksum: the archive is damaged or was changed")
        missing = set(expected) - seen
        if missing:
            raise ArchiveError(f"the archive is missing {len(missing)} file(s), e.g. {sorted(missing)[0]!r}")
    return manifest

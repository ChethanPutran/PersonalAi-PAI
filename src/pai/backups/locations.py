"""Where each backed-up part lives on this server, from the loaded configuration (shared by backup and restore)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pai.utils.sqlite_path import sqlite_path

BACKUPS_SUBDIR = "backups"
DOCUMENTS_DIR = Path("data/documents")  # DocumentUploads' folder (app_context), relative to the working directory
MEMORY_NAMES = ("long_term", "episodic")


@dataclass
class Locations:
    """Paths of every part, as this server's configuration places them."""

    backups_dir: Path
    memory_dbs: dict[str, Path] = field(default_factory=dict)
    overrides_file: Path | None = None
    file_dirs: dict[str, Path] = field(default_factory=dict)


def resolve_locations(config: Any, overrides_file: str | Path | None) -> Locations:
    """Paths from a loaded ``Config`` (memory stores only when they are SQLite files)."""
    directory = config.backups.directory or str(Path(config.storage.data_directory) / BACKUPS_SUBDIR)
    memory: dict[str, Path] = {}
    for name in MEMORY_NAMES:
        store = getattr(config.memory, name)
        try:
            path = sqlite_path(store.db_url)
        except ValueError:
            continue  # not a SQLite store: nothing this backup can copy
        if str(path) != ":memory:":
            memory[name] = path
    files = {"documents": DOCUMENTS_DIR, "notes": Path(config.notes.files_dir)}
    return Locations(
        backups_dir=Path(directory),
        memory_dbs=memory,
        overrides_file=Path(overrides_file) if overrides_file else None,
        file_dirs=files,
    )

"""Per-plugin effective settings, kept under the agent's state dir so enforcement works offline.

One JSON file per plugin (``<state_dir>/plugin_config/<plugin_id>.json``), written atomically, mode 0600.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class PluginConfigStore:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        #: plugin ids whose saved settings file could not be read at the last `load_all` (set aside as `*.corrupt`).
        self.problems: list[str] = []

    def _file(self, plugin_id: str) -> Path:
        if not _SAFE_ID.match(plugin_id) or plugin_id in (".", ".."):
            raise ValueError(f"bad plugin id {plugin_id!r}")
        return self.dir / f"{plugin_id}.json"

    def save(self, plugin_id: str, values: Mapping[str, Any]) -> None:
        target = self._file(plugin_id)
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(dict(values), fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def delete(self, plugin_id: str) -> None:
        self._file(plugin_id).unlink(missing_ok=True)

    def load_all(self) -> dict[str, dict[str, Any]]:
        """Every readable settings file. One that is not valid JSON (or not an object) is set aside as
        ``<plugin>.json.corrupt`` (so it is reported once, and kept for inspection), listed in `problems`, and the
        plugin runs on its defaults until the backend's saved settings are fetched again (see the agent)."""
        out: dict[str, dict[str, Any]] = {}
        self.problems = []
        if not self.dir.is_dir():
            return out
        for f in sorted(self.dir.glob("*.json")):
            try:
                data = json.loads(f.read_text())
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                out[f.stem] = data
            except Exception as exc:  # noqa: BLE001 - any unreadable file is moved aside and recorded in problems
                self.problems.append(f.stem)
                moved = f.with_name(f.name + ".corrupt")
                try:
                    os.replace(f, moved)
                except OSError:
                    moved = f
                logger.error(
                    "The saved settings of plugin %r are unreadable (%s). The file was set aside as %s and the "
                    "plugin uses its defaults until the settings are fetched from the server again.",
                    f.stem,
                    exc,
                    moved,
                )
        return out

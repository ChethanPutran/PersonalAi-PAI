"""Known folders: tell the backend where this device keeps Downloads, Documents and so on.

The backend cannot guess that ``Downloads`` means ``/home/alice/Downloads`` here, so the device reports the folders that
really exist (home plus the XDG user directories). The report only says where things are: it grants no access (the
owner's folder settings still decide that). The XDG file is parsed, never executed, and no subprocess is run.
``root`` is deliberately not reported: the backend takes the first allowed root of the plugin.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

MAX_PATH_CHARS = 512
USER_DIRS_FILE = ".config/user-dirs.dirs"

# XDG key -> the folder name the backend knows. DCIM is a phone folder, so it is not collected here.
_XDG_KEYS: dict[str, str] = {
    "XDG_DOWNLOAD_DIR": "downloads",
    "XDG_DOCUMENTS_DIR": "documents",
    "XDG_PICTURES_DIR": "pictures",
    "XDG_MUSIC_DIR": "music",
    "XDG_VIDEOS_DIR": "videos",
}
_FALLBACK_DIRS: dict[str, str] = {
    "downloads": "Downloads",
    "documents": "Documents",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}
_LINE = re.compile(r"""^\s*(XDG_[A-Z]+_DIR)\s*=\s*(?:"([^"]*)"|'([^']*)'|(\S+))\s*(?:#.*)?$""")


class KnownFoldersPayload(BaseModel):
    """Body of ``POST /devices/{id}/known-folders``."""

    folders: dict[str, str] = Field(default_factory=dict)
    volumes: list[str] = Field(default_factory=list)

    def digest(self) -> str:
        """Stable hash, so an unchanged report is not sent again."""
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()


def _parse_user_dirs(text: str, home: Path) -> dict[str, str]:
    """Read ``XDG_*_DIR="$HOME/..."`` lines; only ``$HOME``-relative or absolute values are accepted."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        match = _LINE.match(line)
        if not match:
            continue
        name = _XDG_KEYS.get(match.group(1))
        if name is None:
            continue
        value = next((g for g in match.groups()[1:] if g is not None), "")
        if value.startswith("$HOME"):
            value = str(home) + value[len("$HOME") :]
        found[name] = value
    return found


def _usable(value: str) -> Path | None:
    """An absolute, bounded, existing directory, or None."""
    if not value or len(value) > MAX_PATH_CHARS or "\x00" in value or not value.startswith("/"):
        return None
    path = Path(value)
    if ".." in path.parts:
        return None
    try:
        return path if path.is_dir() else None
    except OSError:
        return None


def collect(home: Path | None = None) -> KnownFoldersPayload:
    """The folders of this device that exist. Pure: reads the home folder only, never raises."""
    base = Path(home) if home is not None else Path.home()
    folders: dict[str, str] = {}
    if (home_dir := _usable(str(base))) is not None:
        folders["home"] = str(home_dir)
    declared: dict[str, str] = {}
    try:
        declared = _parse_user_dirs((base / USER_DIRS_FILE).read_text(errors="replace"), base)
    except OSError:
        pass  # no XDG file: the usual English names below
    for name, fallback in _FALLBACK_DIRS.items():
        chosen = _usable(declared[name]) if name in declared else None
        if chosen is None and name not in declared:
            chosen = _usable(str(base / fallback))
        if chosen is not None:
            folders[name] = str(chosen)
    return KnownFoldersPayload(folders=folders)


class KnownFoldersReporter:
    """Sends the report after (re)connecting, and again only when it changed."""

    def __init__(self, api: Any, device_id: str | None, home: Path | None = None) -> None:
        self._api = api
        self._device_id = device_id
        self._home = home
        self._last_sent: str | None = None

    async def report(self) -> bool:
        """Send if changed. Never raises: a failed upload is retried at the next connect."""
        if not self._device_id:
            return False
        try:
            payload = collect(self._home)
            digest = payload.digest()
            if digest == self._last_sent:
                return False
            await self._api.request_json(
                "POST", f"/devices/{self._device_id}/known-folders", json=payload.model_dump()
            )
        except Exception as exc:  # noqa: BLE001 - boundary: reporting is best effort
            logger.debug("known folders not reported yet: %s", exc)
            return False
        self._last_sent = digest
        logger.info("Reported %d known folder(s)", len(payload.folders))
        return True

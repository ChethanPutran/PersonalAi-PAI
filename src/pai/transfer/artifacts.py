"""ArtifactStore: files held by the server for one user so a server-side task can read them (task references, Phase 3).

A file that a device produced (a photo) reaches the server through the transfer relay (`transfer.stage`); the checksummed
relay copy is MOVED here instead of being sent on to another device. Ids are `art_<16 hex>`, so they can never be paths;
the owner is checked on every read (another user's id is a plain "not found"); an artifact is deleted when it expires
(default 1 hour) or is removed, and leftovers from a restart are deleted at start. Files are 0600 under a 0700 directory
and are NOT encrypted at rest (use disk encryption on the server).
"""
from __future__ import annotations

import mimetypes
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional

ID_RE = re.compile(r"^art_[0-9a-f]{16}$")
DEFAULT_TTL_SECONDS = 3600.0
MAX_PER_USER = 20


class ArtifactError(Exception):
    pass


@dataclass(frozen=True)
class Artifact:
    id: str
    user_id: str
    name: str
    size: int
    sha256: str
    media_type: str
    path: Path
    expires_at: float


class ArtifactStore:
    def __init__(self, directory: Path, *, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 clock: Callable[[], float] = time.time) -> None:
        self._dir = Path(directory)
        self._ttl = ttl_seconds
        self._clock = clock
        self._items: Dict[str, Artifact] = {}

    def start(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for f in self._dir.glob("art_*"):              # nobody can own these after a restart
            f.unlink(missing_ok=True)

    def add(self, user_id: str, blob: Path, *, name: str, sha256: str, size: int) -> Artifact:
        """Take ownership of `blob` (moved, not copied)."""
        self.sweep()
        if sum(1 for a in self._items.values() if a.user_id == user_id) >= MAX_PER_USER:
            raise ArtifactError(f"you already have {MAX_PER_USER} files held for tasks; wait for them to expire")
        art_id = f"art_{uuid.uuid4().hex[:16]}"
        dest = self._dir / art_id
        os.replace(blob, dest)
        os.chmod(dest, 0o600)
        art = Artifact(id=art_id, user_id=user_id, name=name, size=size, sha256=sha256,
                       media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                       path=dest, expires_at=self._clock() + self._ttl)
        self._items[art_id] = art
        return art

    def get(self, user_id: str, art_id: str) -> Artifact:
        self.sweep()
        art = self._items.get(art_id) if ID_RE.match(str(art_id)) else None
        if art is None or art.user_id != user_id or not art.path.exists():
            raise ArtifactError("that file is not available (it may have expired)")
        return art

    def remove(self, user_id: str, art_id: str) -> None:
        art = self._items.get(art_id)
        if art is not None and art.user_id == user_id:
            self._items.pop(art_id, None)
            art.path.unlink(missing_ok=True)

    def sweep(self) -> None:
        now = self._clock()
        for art_id, art in list(self._items.items()):
            if art.expires_at <= now:
                self._items.pop(art_id, None)
                art.path.unlink(missing_ok=True)

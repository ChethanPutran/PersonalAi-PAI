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
from typing import Any, Callable, Dict, Optional

ID_RE = re.compile(r"^art_[0-9a-f]{16}$")
DEFAULT_TTL_SECONDS = 3600.0
MAX_PER_USER = 20
MAX_CREATED_BYTES = 256 * 1024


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
    origin: Optional[Dict[str, Any]] = None      # who made it: capability, task_id, spec_id, request_id (admin view only)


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

    def add(self, user_id: str, blob: Path, *, name: str, sha256: str, size: int,
            origin: Optional[Dict[str, Any]] = None) -> Artifact:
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
                       path=dest, expires_at=self._clock() + self._ttl, origin=origin)
        self._items[art_id] = art
        return art

    def create(self, user_id: str, data: bytes, *, name: str, origin: Optional[Dict[str, Any]] = None) -> Artifact:
        """A file the SERVER made (artifact.create): written here, then held exactly like one a device staged."""
        import hashlib
        if len(data) > MAX_CREATED_BYTES:
            raise ArtifactError(f"a file made by a task can be at most {MAX_CREATED_BYTES // 1024} KiB")
        tmp = self._dir / f"art_tmp_{uuid.uuid4().hex[:16]}"
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        try:
            return self.add(user_id, tmp, name=name, sha256=hashlib.sha256(data).hexdigest(), size=len(data), origin=origin)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def get(self, user_id: str, art_id: str) -> Artifact:
        self.sweep()
        art = self._items.get(art_id) if ID_RE.match(str(art_id)) else None
        if art is None or art.user_id != user_id or not art.path.exists():
            raise ArtifactError("that file is not available (it may have expired)")
        return art

    def snapshot(self) -> list:
        """Every held file as METADATA ONLY (admin panel): never the content, never the server path."""
        self.sweep()
        now = self._clock()
        return [{"id": a.id, "user_id": a.user_id, "name": a.name, "size_bytes": a.size, "media_type": a.media_type,
                 "sha256": a.sha256, "origin": a.origin, "expires_in_seconds": max(0, int(a.expires_at - now))}
                for a in sorted(self._items.values(), key=lambda a: a.expires_at, reverse=True)]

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

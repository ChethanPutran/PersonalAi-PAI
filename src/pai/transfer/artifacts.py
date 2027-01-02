"""ArtifactStore: files held by the server for one user so a server-side task can read them (task references, Phase 3).

A file that a device produced (a photo) reaches the server through the transfer relay (`transfer.stage`); the checksummed
relay copy is MOVED here instead of being sent on to another device. Ids are `art_<16 hex>`, so they can never be paths;
the owner is checked on every read (another user's id is a plain "not found"); an artifact is deleted when it expires
(default 1 hour) or is removed. Files are 0600 under a 0700 directory and are NOT encrypted at rest (use disk
encryption on the server).

Restart (PAI-ORCH-025, ISS-0002): each file has a small sidecar `<id>.json` (the metadata, written ATOMICALLY and only after
the data file is in place). `start()` keeps an artifact only if its sidecar parses and validates, its data file exists with
the recorded size, and it has not expired; everything else in the directory is removed. The data path is always derived from
the id (never read from the sidecar), the owner and expiry are the recorded ones (a restart does not extend the TTL), and the
checksum is re-checked the first time a restored artifact is read.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

ID_RE = re.compile(r"^art_[0-9a-f]{16}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
META_SUFFIX = ".json"
MAX_META_BYTES = 16 * 1024
DEFAULT_TTL_SECONDS = 3600.0
MAX_PER_USER = 20
#: Texts on their way from one step to the next (``pai.tasks.kept_values``), counted apart from the user's files.
MAX_WORKING_PER_USER = 64
_WORKING = "working"  # in ``origin``
MAX_NAME_CHARS = 512
MAX_MEDIA_TYPE_CHARS = 255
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
    origin: dict[str, Any] | None = None  # who made it: capability, task_id, spec_id, request_id (admin view only)


class ArtifactStore:
    def __init__(
        self, directory: Path, *, ttl_seconds: float = DEFAULT_TTL_SECONDS, clock: Callable[[], float] = time.time
    ) -> None:
        self._dir = Path(directory)
        self._ttl = ttl_seconds
        self._clock = clock
        self._items: dict[str, Artifact] = {}
        self._unverified: set[str] = set()  # restored after a restart: checksum not re-checked yet

    # ---- persistence (sidecar metadata) -----------------------------------------------------------------------------

    def _meta_path(self, art_id: str) -> Path:
        return self._dir / f"{art_id}{META_SUFFIX}"

    def _write_meta(self, art: Artifact) -> None:
        """Write the sidecar atomically (temp file + rename), 0600. Called only after the data file is in place."""
        tmp = self._dir / f"art_tmp_{uuid.uuid4().hex[:16]}{META_SUFFIX}"
        body = json.dumps(
            {
                "v": 1,
                "id": art.id,
                "user_id": art.user_id,
                "name": art.name,
                "size": art.size,
                "sha256": art.sha256,
                "media_type": art.media_type,
                "expires_at": art.expires_at,
                "origin": art.origin,
            }
        )
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.replace(tmp, self._meta_path(art.id))

    def _forget_files(self, art_id: str, data: Path | None = None) -> None:
        (data or self._dir / art_id).unlink(missing_ok=True)
        self._meta_path(art_id).unlink(missing_ok=True)

    def _load_meta(self, meta: Path) -> Artifact | None:
        """The artifact a sidecar describes, or None when anything about it is wrong. Never trusts a path from the file."""
        art_id = meta.name[: -len(META_SUFFIX)]
        try:
            if not ID_RE.match(art_id) or meta.stat().st_size > MAX_META_BYTES:
                return None
            d = json.loads(meta.read_text(encoding="utf-8"))
            if not isinstance(d, dict) or d.get("id") != art_id or d.get("v") != 1:
                return None
            user, name, size, sha, exp = (
                d.get("user_id"),
                d.get("name"),
                d.get("size"),
                d.get("sha256"),
                d.get("expires_at"),
            )
            media, origin = d.get("media_type"), d.get("origin")
            if not (
                isinstance(user, str)
                and user
                and isinstance(name, str)
                and name
                and len(name) <= MAX_NAME_CHARS
                and isinstance(media, str)
                and len(media) <= MAX_MEDIA_TYPE_CHARS
                and isinstance(sha, str)
                and SHA_RE.match(sha)
                and isinstance(size, int)
                and not isinstance(size, bool)
                and size >= 0
                and isinstance(exp, (int, float))
                and not isinstance(exp, bool)
                and (origin is None or isinstance(origin, dict))
            ):
                return None
            data = self._dir / art_id
            if not data.is_file() or data.is_symlink() or data.stat().st_size != size:
                return None
            return Artifact(
                id=art_id,
                user_id=user,
                name=name,
                size=size,
                sha256=sha,
                media_type=media,
                path=data,
                expires_at=float(exp),
                origin=origin,
            )
        except (OSError, ValueError):
            return None

    def start(self) -> None:
        """Create the directory and restore what survived a restart; remove everything else in it."""
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        now, kept, dropped = self._clock(), 0, 0
        keep_files: set[str] = set()
        for meta in sorted(self._dir.glob(f"art_*{META_SUFFIX}")):
            art = self._load_meta(meta)
            if art is None or art.expires_at <= now:
                dropped += 1
                continue
            self._items[art.id] = art
            self._unverified.add(art.id)
            keep_files.update({meta.name, art.id})
            kept += 1
        for f in self._dir.glob("art_*"):  # orphans: data without a sidecar, bad or expired sidecars, temp files
            if f.name not in keep_files:
                f.unlink(missing_ok=True)
        if kept or dropped:
            logger.info("ArtifactStore: restored {} file(s) after a restart, removed {}", kept, dropped)

    def _check_room(self, user_id: str, *, working: bool) -> None:
        limit = MAX_WORKING_PER_USER if working else MAX_PER_USER
        held = sum(a.user_id == user_id and bool((a.origin or {}).get(_WORKING)) is working for a in self._items.values())
        if held >= limit:
            raise ArtifactError(f"you already have {limit} files held for tasks; wait for them to expire")

    def add(
        self, user_id: str, blob: Path, *, name: str, sha256: str, size: int, origin: dict[str, Any] | None = None
    ) -> Artifact:
        """Take ownership of `blob` (moved, not copied)."""
        self.sweep()
        self._check_room(user_id, working=bool((origin or {}).get(_WORKING)))
        art_id = f"art_{uuid.uuid4().hex[:16]}"
        dest = self._dir / art_id
        os.replace(blob, dest)
        os.chmod(dest, 0o600)
        art = Artifact(
            id=art_id,
            user_id=user_id,
            name=name,
            size=size,
            sha256=sha256,
            media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
            path=dest,
            expires_at=self._clock() + self._ttl,
            origin=origin,
        )
        try:
            self._write_meta(art)  # the data file is already in place: a crash here leaves an orphan, removed at start
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        self._items[art_id] = art
        return art

    def create(
        self, user_id: str, data: bytes, *, name: str, origin: dict[str, Any] | None = None, working: bool = False
    ) -> Artifact:
        """A file the SERVER made (artifact.create): written here, then held exactly like one a device staged.

        ``working``: a text between two steps and no file of the user."""
        if working:
            origin = {**(origin or {}), _WORKING: True}
        if len(data) > MAX_CREATED_BYTES:
            raise ArtifactError(f"a file made by a task can be at most {MAX_CREATED_BYTES // 1024} KiB")
        tmp = self._dir / f"art_tmp_{uuid.uuid4().hex[:16]}"
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        try:
            return self.add(
                user_id, tmp, name=name, sha256=hashlib.sha256(data).hexdigest(), size=len(data), origin=origin
            )
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def get(self, user_id: str, art_id: str) -> Artifact:
        self.sweep()
        art = self._items.get(art_id) if ID_RE.match(str(art_id)) else None
        if art is None or art.user_id != user_id or not art.path.exists():
            raise ArtifactError("that file is not available (it may have expired)")
        if art.id in self._unverified and not self._verify(art):
            raise ArtifactError("that file is not available (it may have expired)")
        return art

    def _verify(self, art: Artifact) -> bool:
        """First read after a restart: the bytes must still match the recorded checksum, else the file is dropped."""
        h = hashlib.sha256()
        readable = True
        try:
            with open(art.path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
        except OSError:
            readable = False
        if not readable or h.hexdigest() != art.sha256:
            logger.warning("ArtifactStore: {} no longer matches its checksum; removed", art.id)
            self._items.pop(art.id, None)
            self._unverified.discard(art.id)
            self._forget_files(art.id, art.path)
            return False
        self._unverified.discard(art.id)
        return True

    def snapshot(self) -> list[dict[str, Any]]:
        """Every held file as METADATA ONLY (admin panel): never the content, never the server path."""
        self.sweep()
        now = self._clock()
        return [
            {
                "id": a.id,
                "user_id": a.user_id,
                "name": a.name,
                "size_bytes": a.size,
                "media_type": a.media_type,
                "sha256": a.sha256,
                "origin": a.origin,
                "expires_in_seconds": max(0, int(a.expires_at - now)),
            }
            for a in sorted(self._items.values(), key=lambda a: a.expires_at, reverse=True)
        ]

    def remove(self, user_id: str, art_id: str) -> None:
        art = self._items.get(art_id)
        if art is not None and art.user_id == user_id:
            self._items.pop(art_id, None)
            self._unverified.discard(art_id)
            self._forget_files(art_id, art.path)

    def forget_requests(self, user_id: str, request_ids: set[str]) -> int:
        """Delete the user's held files made by these requests (their chat was deleted)."""
        mine = [
            a.id
            for a in self._items.values()
            if a.user_id == user_id and (a.origin or {}).get("request_id") in request_ids
        ]
        for art_id in mine:
            self.remove(user_id, art_id)
        return len(mine)

    def sweep(self) -> None:
        now = self._clock()
        for art_id, art in list(self._items.items()):
            if art.expires_at <= now:
                self._items.pop(art_id, None)
                self._unverified.discard(art_id)
                self._forget_files(art_id, art.path)

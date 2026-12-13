"""Results the device could not send because the connection was down (survives a restart).

A task can finish on the device while the socket is gone. The result is kept here and sent again, marked ``late``,
once the device reconnects, so the backend learns what really happened instead of guessing ("the action may or may not
have run"). Bounded (count, size, age), owner-only files, one file per request id.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAX_ENTRIES = 50
MAX_BYTES = 256 * 1024
MAX_AGE_SECONDS = 24 * 3600


class ResultOutbox:
    def __init__(
        self,
        directory: Path,
        *,
        max_entries: int = MAX_ENTRIES,
        max_bytes: int = MAX_BYTES,
        max_age: float = MAX_AGE_SECONDS,
    ) -> None:
        self.dir = Path(directory)
        self.max_entries, self.max_bytes, self.max_age = max_entries, max_bytes, max_age

    def _path(self, request_id: str) -> Path:
        safe = "".join(c for c in request_id if c.isalnum() or c in "-_")
        return self.dir / f"{safe}.json"

    def save(self, frame: dict[str, Any]) -> bool:
        """Keep a result frame. False when it is refused (no id, too big) or the disk fails: never raises."""
        request_id = str(frame.get("request_id") or "")
        if not request_id:
            return False
        try:
            data = json.dumps({**frame, "saved_at": time.time()})
            if len(data.encode()) > self.max_bytes:
                logger.warning("Result of %s is too large to keep for resend (%d bytes)", request_id, len(data))
                return False
            self.dir.mkdir(parents=True, exist_ok=True)
            self._prune()
            path = self._path(request_id)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(data)
            return True
        except OSError as exc:
            logger.warning("Could not keep result of %s for resend: %s", request_id, exc)
            return False

    def pending(self) -> list[dict[str, Any]]:
        """Frames to resend, oldest first, each marked ``late``. Expired or unreadable files are dropped."""
        out: list[dict[str, Any]] = []
        if not self.dir.is_dir():
            return out
        now = time.time()
        for path in sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime):
            try:
                frame = json.loads(path.read_text())
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                continue
            if now - float(frame.pop("saved_at", 0) or 0) > self.max_age:
                path.unlink(missing_ok=True)
                continue
            frame["late"] = True
            out.append(frame)
        return out

    def ids(self) -> list[str]:
        """Request ids of the results held (file names only: cheap enough for every heartbeat)."""
        return sorted(p.stem for p in self.dir.glob("*.json")) if self.dir.is_dir() else []

    def remove(self, request_id: str) -> None:
        self._path(request_id).unlink(missing_ok=True)

    def _prune(self) -> None:
        files = sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for path in files[: max(0, len(files) - self.max_entries + 1)]:
            path.unlink(missing_ok=True)

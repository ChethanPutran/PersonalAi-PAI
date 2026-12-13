"""Persistent update state: what is installed, what is staged, what is pending confirmation, what is known bad.

One JSON file, written atomically (temp file, fsync, rename) and changed only inside ``StateStore.transaction()``,
which holds an inter-process file lock so the app, the launcher and a CLI can all touch it safely.
"""

from __future__ import annotations

import contextlib
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

try:  # POSIX; on Windows only an in-process lock is available
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

HISTORY_LIMIT = 50


def utcnow() -> datetime:
    return datetime.now(UTC)


class HistoryEntry(BaseModel):
    at: datetime
    event: str
    version: str | None = None
    detail: str = ""


class StagedUpdate(BaseModel):
    version: str
    path: str
    sha256: str
    size: int
    at: datetime


class PendingConfirm(BaseModel):
    """Written BEFORE a new version is activated, so a crash in the middle still ends in a rollback."""

    version: str
    previous: str | None = None
    activated_at: datetime
    deadline: datetime
    boot_attempts: int = 0
    restart_required: bool = True


class BadVersion(BaseModel):
    reason: str
    at: datetime


class ComponentState(BaseModel):
    installed: str | None = None
    previous: str | None = None
    staged: StagedUpdate | None = None
    pending: PendingConfirm | None = None
    bad: dict[str, BadVersion] = Field(default_factory=dict)
    failures: dict[str, int] = Field(default_factory=dict)
    retry_after: dict[str, datetime] = Field(default_factory=dict)
    last_error: str | None = None
    history: list[HistoryEntry] = Field(default_factory=list)

    def log(self, event: str, version: str | None = None, detail: str = "") -> None:
        self.history.append(HistoryEntry(at=utcnow(), event=event, version=version, detail=detail[:500]))
        del self.history[:-HISTORY_LIMIT]


class UpdateState(BaseModel):
    version: int = 1
    install_id: str = Field(default_factory=lambda: uuid.uuid4().hex)  # stable id for staged-rollout bucketing
    sequences: dict[str, int] = Field(default_factory=dict)  # channel -> highest manifest sequence seen
    etags: dict[str, str] = Field(default_factory=dict)
    last_check_at: datetime | None = None
    last_check_error: str | None = None
    components: dict[str, ComponentState] = Field(default_factory=dict)

    def component(self, component_id: str) -> ComponentState:
        return self.components.setdefault(component_id, ComponentState())


_process_lock = threading.RLock()


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.path.with_name(self.path.name + ".lock")

    def read(self) -> UpdateState:
        """Lock-free read; the file is replaced atomically so it is always whole."""
        try:
            return UpdateState.model_validate_json(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return UpdateState()
        except ValueError:  # (an OSError is a transient problem, not corruption: let it surface)
            # A corrupt file must not wedge updates forever; keep it for inspection and start clean.
            with contextlib.suppress(OSError):
                self.path.replace(self.path.with_name(f"{self.path.name}.corrupt-{int(utcnow().timestamp())}"))
            return UpdateState()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[UpdateState]:
        with _process_lock:
            fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                state = self.read()
                yield state
                self._write(state)
            finally:
                if fcntl is not None:
                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _write(self, state: UpdateState) -> None:
        data = state.model_dump_json(indent=1).encode()
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        with contextlib.suppress(OSError):  # make the rename itself durable
            dfd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)

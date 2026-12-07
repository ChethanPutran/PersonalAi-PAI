"""One device agent per state directory.

Two agents on the same state dir share one device id, and the backend keeps one WebSocket per device:
the second silently kicks the first off (ending live terminals, watches, transfers). So the agent takes
an exclusive lock on ``<state_dir>/agent.lock`` before it starts and refuses to run if it is held.

The lock is an OS advisory lock (``flock``): it is released when the process dies, however it dies, so a
crash never leaves a stale lock. Platforms without ``fcntl`` (Windows) skip the check.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

try:
    import fcntl
except ImportError:          # Windows: no flock; the check is skipped
    fcntl = None             # type: ignore[assignment]

LOCK_NAME = "agent.lock"


class AgentAlreadyRunning(RuntimeError):
    def __init__(self, lock_path: Path, pid: Optional[int]):
        self.lock_path = lock_path
        self.pid = pid
        who = f" (pid {pid})" if pid else ""
        super().__init__(
            f"another pai-device agent{who} is already running for this device "
            f"(state dir {lock_path.parent}). Starting a second one would disconnect the first. "
            "Use `pai-device <command>` (for example `pai-device installed`) to inspect or manage "
            "this device, or stop the running agent first.")


class InstanceLock:
    """Hold for the lifetime of the agent: ``with InstanceLock(state_dir): ...``."""

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / LOCK_NAME
        self._fd: Optional[int] = None

    def acquire(self) -> "InstanceLock":
        if fcntl is None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pid = _read_pid(fd)
            os.close(fd)
            raise AgentAlreadyRunning(self.path, pid) from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)       # closing drops the flock
            finally:
                self._fd = None

    def __enter__(self) -> "InstanceLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def _read_pid(fd: int) -> Optional[int]:
    try:
        raw = os.pread(fd, 32, 0).decode().strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None

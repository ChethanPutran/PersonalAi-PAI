"""A live shell for the owner (backend frames ``terminal.*``; see ``pai/terminal/README.md`` on the backend).

Frames in:  ``terminal.open`` (session_id, cols, rows)  ``terminal.input`` (data)  ``terminal.resize``  ``terminal.close``
Frames out: ``terminal.ready``  ``terminal.output`` (base64 bytes)  ``terminal.exit`` (code, reason)

* Fail closed: nothing opens until the owner's ``allow_terminal`` switch has been reported for THIS device, and the
  switch is checked again on every input batch. Turning it off, or losing the backend, kills every shell at once.
* The shell runs as the user running this agent, in a new session with its own pseudo-terminal: it can do what that
  user can do and nothing more. Not sandboxed on purpose: the point is to configure and inspect the device.
* Nothing typed or printed is logged or kept; log lines carry session ids and reasons only.
"""
from __future__ import annotations

import asyncio
import base64
import fcntl
import logging
import os
import pty
import re
import signal
import struct
import termios
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional

logger = logging.getLogger(__name__)

SESSION_ID_RE = re.compile(r"^trm_[0-9a-f]{16}$")
MAX_SESSIONS = 3
READ_CHUNK = 16 * 1024
MAX_INPUT_BYTES = 16 * 1024
TERMINAL_OFF = "the terminal is turned off on this device: turn it on in this device's settings"

Send = Callable[[Dict[str, Any]], Awaitable[None]]


def _winsize(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _dim(value: Any, lo: int, hi: int, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(lo, min(hi, value))


@dataclass
class _Shell:
    id: str
    pid: int
    fd: int
    task: Optional[asyncio.Task] = None
    closing: bool = False
    readable: asyncio.Event = field(default_factory=asyncio.Event)


class TerminalRunner:
    def __init__(self, send: Send, *, allowed: Callable[[], bool], shell: Optional[str] = None) -> None:
        self._send = send
        self._allowed = allowed
        self._shell = shell
        self._shells: Dict[str, _Shell] = {}

    def active(self) -> int:
        return len(self._shells)

    # ------------------------------------------------------------------ frames from the backend
    async def handle(self, frame: Dict[str, Any]) -> None:
        sid = frame.get("session_id")
        if not isinstance(sid, str) or not SESSION_ID_RE.match(sid):
            logger.warning("ignoring a terminal frame with a bad session id")
            return
        kind = frame.get("type")
        if kind == "terminal.open":
            await self._open(sid, frame)
        elif kind == "terminal.close":
            await self._close(sid, "closed by the backend", notify=False)
        elif kind == "terminal.input":
            await self._input(sid, frame.get("data"))
        elif kind == "terminal.resize":
            sh = self._shells.get(sid)
            if sh is not None and self._allowed():
                try:
                    _winsize(sh.fd, _dim(frame.get("cols"), 20, 500, 80), _dim(frame.get("rows"), 5, 200, 24))
                except OSError:
                    pass

    async def _exit(self, sid: str, reason: str, code: Optional[int] = None) -> None:
        try:
            await self._send({"type": "terminal.exit", "session_id": sid, "code": code, "reason": reason})
        except Exception:
            logger.debug("could not send a terminal frame")

    async def _open(self, sid: str, frame: Dict[str, Any]) -> None:
        if sid in self._shells:
            return
        if not self._allowed():
            await self._exit(sid, TERMINAL_OFF)
            return
        if len(self._shells) >= MAX_SESSIONS:
            await self._exit(sid, f"this device already has {MAX_SESSIONS} terminals open")
            return
        cols, rows = _dim(frame.get("cols"), 20, 500, 80), _dim(frame.get("rows"), 5, 200, 24)
        shell = self._shell or os.environ.get("SHELL") or "/bin/bash"
        if not os.path.exists(shell):
            shell = "/bin/sh"
        try:
            pid, fd = pty.fork()
        except OSError:
            logger.exception("terminal %s could not start", sid)
            await self._exit(sid, "this device could not start a shell")
            return
        if pid == 0:                                   # child: becomes the shell (its own session and controlling tty)
            try:
                env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", PAI_TERMINAL="1")
                os.chdir(os.environ.get("HOME") or "/")
                os.execvpe(shell, [shell, "-l"] if shell.endswith("bash") else [shell], env)
            finally:
                os._exit(127)
        try:
            _winsize(fd, cols, rows)
            os.set_blocking(fd, False)
        except OSError:
            pass
        sh = _Shell(id=sid, pid=pid, fd=fd)
        self._shells[sid] = sh
        loop = asyncio.get_running_loop()
        loop.add_reader(fd, sh.readable.set)
        sh.task = asyncio.create_task(self._pump(sh), name=f"terminal:{sid}")
        logger.info("terminal %s opened", sid)
        await self._send({"type": "terminal.ready", "session_id": sid})

    async def _input(self, sid: str, data: Any) -> None:
        sh = self._shells.get(sid)
        if sh is None:
            return
        if not self._allowed():                         # the owner switched it off: end now, do not write another byte
            await self._close(sid, TERMINAL_OFF)
            return
        if not isinstance(data, str) or not data:
            return
        raw = data.encode("utf-8")[:MAX_INPUT_BYTES]
        try:
            while raw:
                try:
                    n = os.write(sh.fd, raw)
                    raw = raw[n:]
                except BlockingIOError:
                    await asyncio.sleep(0.01)
        except OSError:
            pass                                        # the shell is gone; the pump reports the exit

    # ------------------------------------------------------------------ output
    async def _pump(self, sh: _Shell) -> None:
        """Read the pty, one chunk at a time; awaiting the send is the back-pressure (the shell blocks when we lag)."""
        code: Optional[int] = None
        try:
            while True:
                await sh.readable.wait()
                sh.readable.clear()
                try:
                    chunk = os.read(sh.fd, READ_CHUNK)
                except BlockingIOError:
                    continue
                except OSError:                          # EIO: the shell closed its side
                    break
                if not chunk:
                    break
                await self._send({"type": "terminal.output", "session_id": sh.id,
                                  "data": base64.b64encode(chunk).decode("ascii")})
                sh.readable.set()                        # there may be more: read again before sleeping
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("terminal %s failed", sh.id)
        if self._shells.get(sh.id) is sh and not sh.closing:
            code = await self._reap(sh)
            await self._close(sh.id, "the shell ended", code=code, notify=True, from_pump=True)

    async def _reap(self, sh: _Shell) -> Optional[int]:
        for _ in range(20):
            try:
                pid, status = os.waitpid(sh.pid, os.WNOHANG)
            except ChildProcessError:
                return None
            if pid:
                return os.waitstatus_to_exitcode(status)
            await asyncio.sleep(0.05)
        return None

    # ------------------------------------------------------------------ closing
    async def _close(self, sid: str, why: str, *, code: Optional[int] = None, notify: bool = True,
                     from_pump: bool = False) -> None:
        sh = self._shells.pop(sid, None)
        if sh is None:
            return
        sh.closing = True
        try:
            asyncio.get_running_loop().remove_reader(sh.fd)
        except Exception:
            pass
        if code is None:
            await self._kill(sh)
        try:
            os.close(sh.fd)
        except OSError:
            pass
        task = sh.task
        if task is not None and not from_pump and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        logger.info("terminal %s closed (%s)", sid, why)
        if notify:
            await self._exit(sid, why, code)

    @staticmethod
    async def _kill(sh: _Shell) -> None:
        """Hang up the shell's whole session (SIGHUP, then SIGKILL if it lingers) and reap it: nothing is left behind."""
        for sig, wait_s in ((signal.SIGHUP, 0.5), (signal.SIGKILL, 1.0)):
            try:
                os.killpg(sh.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
            for _ in range(int(wait_s / 0.02)):
                try:
                    pid, _status = os.waitpid(sh.pid, os.WNOHANG)
                except ChildProcessError:
                    return
                if pid:
                    return
                await asyncio.sleep(0.02)

    async def stop_all(self, why: str = "stopped") -> None:
        """The WebSocket dropped or the switch went off: no shell outlives either."""
        for sid in list(self._shells):
            await self._close(sid, why)

"""Sending and receiving one file. Every failure is reported to the backend in plain words; nothing half-written
is left behind."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx

from ..path_policy import PathPolicy, resolve
from ..watch.policy import path_refusal
from .client import TransferClient

logger = logging.getLogger(__name__)

MAX_BYTES = 1024 ** 3
CHUNK = 4 * 1024 * 1024
RETRIES = 5
DEFAULT_DIR = "~/PAI Transfers"


NEEDS_FILES_PLUGIN = ("file sharing needs the Files plugin: install and enable it on this device first "
                      "(Plugins > Files)")
NO_FOLDERS = ("no folder is allowed in the Files plugin on this device yet: add one in the Files plugin "
              "settings first")


def transfer_refusal(path: str, values: Optional[Dict[str, Any]], capability: str, installed: bool) -> Optional[str]:
    """Why this device may not read (``files.read``) or write (``files.write``) ``path`` for a transfer, else None.

    Stricter than a watch: the Files plugin must be installed, and only the folders the user allowed in it are
    used. There is no default-folder fallback. The one exception is PAI's own inbox (``~/PAI Transfers``), where
    received files go when the sender names no folder; denied folders and read-only still apply to it."""
    if not installed:
        return NEEDS_FILES_PLUGIN
    policy = PathPolicy.from_values(values or {})
    allowed = list(policy.allowed)
    if capability == "files.write":
        allowed.append(DEFAULT_DIR)
    if not allowed:
        return NO_FOLDERS
    effective = {"allowedPaths": allowed, "deniedPaths": list(policy.denied), "readOnly": policy.read_only}
    refusal = path_refusal(path, effective, capability)
    if refusal and not policy.allowed and capability == "files.read":
        return NO_FOLDERS
    return refusal


def sha256_file(path: str, upto: Optional[int] = None) -> str:
    h = hashlib.sha256()
    left = upto
    with open(path, "rb") as f:
        while True:
            n = 1024 * 1024 if left is None else min(1024 * 1024, left)
            if n == 0:
                break
            b = f.read(n)
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def clean_name(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*')[:200].strip(". ")
    return base or "file"


def _log_progress(kind: str, tid: str, done: int, total: int, last: list) -> None:
    """One line per 10 % in the device log (the live view for the user is the backend's progress feed)."""
    if total and done * 10 // total > last[0]:
        last[0] = done * 10 // total
        logger.info("transfer %s %s: %d%% (%d / %d MB)", tid, kind, last[0] * 10, done // 1048576, total // 1048576)


def unique_target(directory: str, name: str) -> str:
    """A path in ``directory`` that does not exist yet: name, name (1).ext, name (2).ext ..."""
    stem, ext = os.path.splitext(name)
    candidate, n = os.path.join(directory, name), 0
    while os.path.lexists(candidate):
        n += 1
        candidate = os.path.join(directory, f"{stem} ({n}){ext}")
    return candidate


class TransferHandler:
    def __init__(self, client: TransferClient, files_values: Callable[[], Optional[Dict[str, Any]]], *,
                 files_installed: Optional[Callable[[], bool]] = None,
                 max_bytes: int = MAX_BYTES, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 concurrency: int = 2) -> None:
        self._c = client
        self._values = files_values
        # Without an explicit answer, "the Files plugin has stored settings" is the sign it is installed.
        self._installed = files_installed or (lambda: files_values() is not None)
        self._max = max_bytes
        self._sleep = sleep
        self._slots = asyncio.Semaphore(concurrency)

    async def handle(self, message: Dict[str, Any]) -> None:
        tid = str(message.get("transfer_id") or "")
        if not tid or message.get("type") not in ("transfer.upload", "transfer.download"):
            return
        async with self._slots:
            try:
                if message.get("type") == "transfer.upload":
                    await self.upload(tid, str(message.get("path") or ""), message.get("max_bytes"))
                else:
                    await self.download(tid, message)
            except asyncio.CancelledError:
                raise
            except _Refused as exc:
                await self._c.fail(tid, str(exc))
            except Exception as exc:
                logger.exception("transfer %s failed", tid)
                await self._c.fail(tid, f"{type(exc).__name__}: {exc}")

    def _limit(self, server_max: Any) -> int:
        return min(self._max, int(server_max)) if isinstance(server_max, int) and server_max > 0 else self._max

    # ------------------------------------------------------------------ sending
    async def upload(self, tid: str, path: str, server_max: Any = None) -> None:
        refusal = transfer_refusal(path, self._values(), "files.read", self._installed())
        if refusal:
            raise _Refused(f"this device will not send that file: {refusal}")
        real = resolve(path)
        try:
            st = os.stat(real)
        except FileNotFoundError:
            raise _Refused("the file does not exist on this device") from None
        except OSError as exc:
            raise _Refused(f"cannot read the file: {exc.strerror or exc}") from None
        if not os.path.isfile(real):
            raise _Refused("that is not a regular file (folders cannot be sent; send one file at a time)")
        if st.st_size > self._limit(server_max):
            raise _Refused(f"the file is larger than the {self._limit(server_max) // 1024**2} MB limit")
        digest = await asyncio.to_thread(sha256_file, real)
        info = await self._c.begin(tid, st.st_size, digest, os.path.basename(real))
        pos = int(info.get("received") or 0)
        failures, last = 0, [0]
        with open(real, "rb") as f:
            while pos < st.st_size:
                f.seek(pos)
                block = f.read(min(CHUNK, st.st_size - pos))
                if not block:
                    raise _Refused("the file got shorter while it was being sent")
                try:
                    pos = await self._c.put_chunk(tid, pos, block)
                    failures = 0
                    _log_progress("sending", tid, pos, st.st_size, last)
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    failures += 1
                    if failures > RETRIES or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (409, 500, 502, 503, 504)):
                        raise
                    await self._sleep(min(2 ** failures, 20))
                    try:                                              # where did the server get to?
                        pos = int((await self._c.get(tid)).get("received", pos))
                    except Exception:
                        pass
        after = os.stat(real)
        if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            raise _Refused("the file changed while it was being sent; try again when it is not being written")
        await self._c.finish(tid)

    # ------------------------------------------------------------------ receiving
    def _destination(self, dest_path: Optional[str], filename: str) -> str:
        name = clean_name(filename)
        if not dest_path:
            directory = resolve(DEFAULT_DIR)
        else:
            raw = os.path.expanduser(dest_path)
            if dest_path.endswith("/") or os.path.isdir(raw):
                directory = resolve(raw)
            else:
                directory, name = resolve(os.path.dirname(raw) or "."), clean_name(os.path.basename(raw))
        refusal = transfer_refusal(os.path.join(directory, name), self._values(), "files.write", self._installed())
        if refusal:
            raise _Refused(f"this device will not save a file there: {refusal}")
        return os.path.join(directory, name)

    async def download(self, tid: str, message: Dict[str, Any]) -> None:
        size, sha = message.get("size"), str(message.get("sha256") or "")
        if not isinstance(size, int) or size < 0 or len(sha) != 64:
            raise _Refused("the backend sent an invalid transfer")
        if size > self._limit(message.get("max_bytes")):
            raise _Refused(f"the file is larger than this device's {self._limit(message.get('max_bytes')) // 1024**2} MB limit")
        target = self._destination(message.get("dest_path"), str(message.get("filename") or "file"))
        directory = os.path.dirname(target)
        os.makedirs(directory, exist_ok=True)
        free = shutil.disk_usage(directory).free
        if free < size + 16 * 1024 * 1024:
            raise _Refused(f"not enough free space on this device ({free // 1024**2} MB free)")
        part = os.path.join(directory, f".pai-{tid}.part")

        offset = os.path.getsize(part) if os.path.exists(part) else 0
        if offset > size:
            os.unlink(part)
            offset = 0
        h = hashlib.sha256()
        if offset:                                                    # a partial copy from before: re-hash it, then continue
            with open(part, "rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
        try:
            failures, last = 0, [0]
            while offset < size:
                try:
                    with open(part, "ab") as out:
                        async for block in self._c.download(tid, offset):
                            out.write(block)
                            h.update(block)
                            offset += len(block)
                            _log_progress("receiving", tid, offset, size, last)
                    failures = 0
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    failures += 1
                    if failures > RETRIES or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500):
                        raise
                    await self._sleep(min(2 ** failures, 20))
                    offset = os.path.getsize(part)                    # keep what was written; the hash must match it
                    h = hashlib.sha256()
                    with open(part, "rb") as f:
                        for block in iter(lambda: f.read(1024 * 1024), b""):
                            h.update(block)
            if offset != size or h.hexdigest() != sha:
                raise _Refused("the received file does not match its checksum; it was discarded")
            final = unique_target(directory, os.path.basename(target))
            try:
                os.link(part, final)                                  # atomic and never replaces an existing file
            except FileExistsError:
                final = unique_target(directory, os.path.basename(target))
                os.link(part, final)
            except OSError:
                os.rename(part, final)
            os.chmod(final, 0o644)                                    # received files are never executable
            await self._c.complete(tid, final)
        finally:
            try:                                                      # the partial copy never outlives this call
                os.unlink(part)
            except OSError:
                pass


class _Refused(Exception):
    """A refusal that is the user's to read (plain words), not a crash."""

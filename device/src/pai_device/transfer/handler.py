"""Sending and receiving one file. Every failure is reported to the backend in plain words; nothing half-written
is left behind."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from ..blobs import is_blob_file
from ..files_policy import NO_FOLDERS, needs_files_plugin, strict_refusal  # noqa: F401  (re-exported for callers)
from ..path_policy import resolve
from .client import TransferClient

logger = logging.getLogger(__name__)

MAX_BYTES = 1024**3
CHUNK = 4 * 1024 * 1024
SHA256_HEX_LEN = 64
HTTP_SERVER_ERROR = 500
HTTP_CONFLICT = 409
PAUSED = "paused"
# The server's ids are ``xfer_<16 hex>``; the id becomes part of a file name here, so nothing else is accepted.
SAFE_TRANSFER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RETRIES = 5
DEFAULT_DIR = "~/PAI Transfers"


NEEDS_FILES_PLUGIN = needs_files_plugin("file sharing")


def transfer_refusal(path: str, values: dict[str, Any] | None, capability: str, installed: bool) -> str | None:
    """Why this device may not read (``files.read``) or write (``files.write``) ``path`` for a transfer, else None.

    The strict rule of ``files_policy`` (Files plugin required, only its allowed folders, no default fallback), plus
    PAI's own inbox (``~/PAI Transfers``) for received files when the sender names no folder."""
    # A binary result a plugin handed back (a photo, a screenshot) lives in PAI's own blob folder: the device may send
    # it whatever the owner's folder rules say, because the plugin produced it for the owner's request (PAI-PLG-016).
    if capability == "files.read" and is_blob_file(path):
        return None
    return strict_refusal(
        path,
        values,
        capability,
        installed,
        what="file sharing",
        own_roots=[DEFAULT_DIR] if capability == "files.write" else (),
    )


def sha256_file(path: str, upto: int | None = None) -> str:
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
    def __init__(
        self,
        client: TransferClient,
        files_values: Callable[[], dict[str, Any] | None],
        *,
        files_installed: Callable[[], bool] | None = None,
        max_bytes: int = MAX_BYTES,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        concurrency: int = 2,
    ) -> None:
        self._c = client
        self._values = files_values
        # Without an explicit answer, "the Files plugin has stored settings" is the sign it is installed.
        self._installed = files_installed or (lambda: files_values() is not None)
        self._max = max_bytes
        self._sleep = sleep
        self._slots = asyncio.Semaphore(concurrency)
        self._paused: set[str] = set()  # the owner paused these: stop between chunks, keep what arrived
        self._running: set[str] = set()  # one send / receive per transfer at a time

    def pause(self, tid: str) -> None:
        """``transfer.pause``: the running send or receive of ``tid`` stops at its next chunk, without a failure."""
        if tid:
            self._paused.add(tid)

    async def handle(self, message: dict[str, Any]) -> None:
        tid = str(message.get("transfer_id") or "")
        kind = message.get("type")
        if tid and not SAFE_TRANSFER_ID.match(tid):
            logger.warning("transfer frame with an unsafe transfer id ignored")
            return
        if kind == "transfer.pause":
            self.pause(tid)
            return
        if not tid or kind not in ("transfer.upload", "transfer.download"):
            return
        self._paused.discard(tid)  # a new upload / download frame is the resume
        if tid in self._running:  # still running (a resume that came before it noticed the pause): carry on
            return
        self._running.add(tid)
        try:
            async with self._slots:
                if kind == "transfer.upload":
                    await self.upload(tid, str(message.get("path") or ""), message.get("max_bytes"))
                else:
                    await self.download(tid, message)
        except asyncio.CancelledError:
            raise
        except _Paused:
            logger.info("transfer %s paused; what arrived is kept", tid)
        except _Refused as exc:
            await self._c.fail(tid, str(exc))
        except Exception as exc:
            if await self._is_paused_on_server(tid):
                logger.info("transfer %s paused; what arrived is kept", tid)
            else:
                logger.exception("transfer %s failed", tid)
                await self._c.fail(tid, f"{type(exc).__name__}: {exc}")
        finally:
            self._running.discard(tid)

    def _check_paused(self, tid: str) -> None:
        if tid in self._paused:
            raise _Paused(tid)

    async def _is_paused_on_server(self, tid: str) -> bool:
        """A refused chunk or download may mean the owner paused it and this device missed the frame."""
        try:
            return (await self._c.get(tid)).get("status") == PAUSED
        except Exception:  # noqa: BLE001 - unknown means "not paused": the failure is reported as before
            return False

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
                self._check_paused(tid)
                f.seek(pos)
                block = f.read(min(CHUNK, st.st_size - pos))
                if not block:
                    raise _Refused("the file got shorter while it was being sent")
                try:
                    pos = await self._c.put_chunk(tid, pos, block)
                    failures = 0
                    _log_progress("sending", tid, pos, st.st_size, last)
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code == HTTP_CONFLICT
                        and await self._is_paused_on_server(tid)
                    ):
                        raise _Paused(tid) from None
                    failures += 1
                    if failures > RETRIES or (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code not in (409, 500, 502, 503, 504)
                    ):
                        raise
                    await self._sleep(min(2**failures, 20))
                    # where did the server get to? (best effort: keep the old position if it does not say)
                    with contextlib.suppress(Exception):
                        pos = int((await self._c.get(tid)).get("received", pos))
        after = os.stat(real)
        if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            raise _Refused("the file changed while it was being sent; try again when it is not being written")
        await self._c.finish(tid)

    # ------------------------------------------------------------------ receiving
    def _destination(self, dest_path: str | None, filename: str) -> str:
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

    async def download(self, tid: str, message: dict[str, Any]) -> None:
        size, sha = message.get("size"), str(message.get("sha256") or "")
        if not isinstance(size, int) or size < 0 or len(sha) != SHA256_HEX_LEN:
            raise _Refused("the backend sent an invalid transfer")
        if size > self._limit(message.get("max_bytes")):
            raise _Refused(
                f"the file is larger than this device's {self._limit(message.get('max_bytes')) // 1024**2} MB limit"
            )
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
        if offset:  # a partial copy from before: re-hash it, then continue
            with open(part, "rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
        keep_part = False
        try:
            failures, last = 0, [0]
            while offset < size:
                self._check_paused(tid)
                try:
                    with open(part, "ab") as out:
                        async for block in self._c.download(tid, offset):
                            if tid in self._paused:
                                break
                            out.write(block)
                            h.update(block)
                            offset += len(block)
                            _log_progress("receiving", tid, offset, size, last)
                    failures = 0
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code == HTTP_CONFLICT
                        and await self._is_paused_on_server(tid)
                    ):
                        raise _Paused(tid) from None
                    failures += 1
                    if failures > RETRIES or (
                        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < HTTP_SERVER_ERROR
                    ):
                        raise
                    await self._sleep(min(2**failures, 20))
                    offset = os.path.getsize(part)  # keep what was written; the hash must match it
                    h = hashlib.sha256()
                    with open(part, "rb") as f:
                        for block in iter(lambda: f.read(1024 * 1024), b""):
                            h.update(block)
            if offset != size or h.hexdigest() != sha:
                raise _Refused("the received file does not match its checksum; it was discarded")
            final = unique_target(directory, os.path.basename(target))
            try:
                os.link(part, final)  # atomic and never replaces an existing file
            except FileExistsError:
                final = unique_target(directory, os.path.basename(target))
                os.link(part, final)
            except OSError:
                os.rename(part, final)
            os.chmod(final, 0o644)  # received files are never executable
            await self._c.complete(tid, final)
        except _Paused:
            keep_part = True  # Resume continues from it (a Range request from its size)
            raise
        finally:
            if not keep_part:
                try:  # the partial copy never outlives this call, unless the transfer is paused
                    os.unlink(part)
                except OSError:
                    pass


class _Paused(Exception):
    """The owner paused this transfer: stop quietly, nothing is reported as a failure."""


class _Refused(Exception):
    """A refusal that is the user's to read (plain words), not a crash."""

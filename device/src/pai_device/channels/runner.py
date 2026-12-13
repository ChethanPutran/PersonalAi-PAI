"""Runs the channels the backend opens on this device: one small task per channel (design sections 6 and 7).

Frames in (from the backend):  ``channel.open`` ``channel.close`` ``channel.update`` ``channel.keepalive``
Frames out (to the backend):   ``channel.data`` ``channel.event``

* **Refusal.** If this device will not open a channel it answers with a ``channel.event`` of kind ``source_error`` and
  a plain-words reason as its FIRST frame; the backend treats that as a refusal. A device refuses when streaming is
  off (fail closed until the owner's switch is reported), when the Files plugin or its folder rules do not allow the
  file, when the request comes from outside and remote use is off, when a pattern is invalid, or when it already has
  too many channels. Every spec is re-validated here; nothing the backend sent is trusted.
* **Lease.** ``channel.open`` carries ``lease_s``. Any backend frame for the channel renews it. If none arrives for
  ``lease_s`` (the backend crashed) or the WebSocket drops, the reader stops and the channel is forgotten, without
  waiting for a ``channel.close`` that will never come.
* **Snapshot.** ``follow: false`` sends the backlog, the last batch flagged ``final``, and stops.
* **Content.** Lines exist only in the batch being sent. Nothing is logged or stored: log messages carry ids, counts
  and reasons, never line content.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..files_policy import strict_refusal
from .log_tail import Batcher, Limits, LogTailReader, Poll, parse_spec
from .redact import RedactError, build_redactor

logger = logging.getLogger(__name__)

KINDS = ["log.tail/1"]
UPDATABLE = {"log.tail": {"backlog_lines"}}
CHANNEL_ID_RE = re.compile(r"^chn_[0-9a-f]{16}$")
MAX_CHANNELS = 5
MIN_LEASE_S = 5
MAX_LEASE_S = 600
MAX_BACKLOG_LINES = 1000
POLL_S = 0.25
MISSING_GIVE_UP_S = 30.0
BACKLOG_FRAME_ITEMS = 200
BACKLOG_FRAME_BYTES = 64 * 1024
DEFAULT_LEASE_S = 45

Send = Callable[[dict[str, Any]], Awaitable[None]]
STREAMING_OFF = "log streaming is turned off on this device: turn it on in this device's settings"
REMOTE_OFF = "remote use is turned off on this device"


@dataclass
class _Channel:
    id: str
    path: str
    follow: bool
    lease_s: int
    last_frame: float
    requested_by: str | None
    task: asyncio.Task | None = None
    batch: int = 0
    backlog_lines: int = 200
    closing: bool = False


class ChannelRunner:
    def __init__(
        self,
        send: Send,
        *,
        files_values: Callable[[], dict[str, Any] | None],
        files_installed: Callable[[], bool],
        streaming_allowed: Callable[[], bool],
        remote_invoke_allowed: Callable[[str | None], bool] = lambda requested_by: True,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        poll_s: float = POLL_S,
    ) -> None:
        self._send = send
        self._values = files_values
        self._installed = files_installed
        self._streaming_allowed = streaming_allowed
        self._remote_ok = remote_invoke_allowed
        self._clock = clock
        self._wall = wall
        self._poll_s = poll_s
        self._channels: dict[str, _Channel] = {}

    # ------------------------------------------------------------------ introspection
    def kinds(self) -> list[str]:
        return list(KINDS)

    def active(self) -> list[dict[str, Any]]:
        """What is being read right now, for the device's own view (never any content)."""
        return [
            {"channel_id": c.id, "path": c.path, "follow": c.follow, "requested_by": c.requested_by}
            for c in self._channels.values()
        ]

    # ------------------------------------------------------------------ frames from the backend
    async def handle(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        cid = frame.get("channel_id")
        if not isinstance(cid, str) or not CHANNEL_ID_RE.match(cid):
            logger.warning("ignoring a channel frame with a bad channel id")
            return
        if kind == "channel.open":
            await self._open(cid, frame)
        elif kind == "channel.close":
            await self._close(cid, "closed by the backend")
        elif kind == "channel.keepalive":
            self._renew(cid)
        elif kind == "channel.update":
            await self._update(cid, frame)

    def _renew(self, cid: str) -> None:
        ch = self._channels.get(cid)
        if ch is not None:
            ch.last_frame = self._clock()

    async def _refuse(self, cid: str, reason: str) -> None:
        logger.info("channel %s refused: %s", cid, reason)
        await self._emit({"type": "channel.event", "channel_id": cid, "kind": "source_error", "detail": reason[:500]})

    # ------------------------------------------------------------------ open
    async def _open(self, cid: str, frame: dict[str, Any]) -> None:
        existing = self._channels.get(cid)
        if existing is not None:  # a re-open (after the source was lost): replace the reader
            await self._close(cid, "re-opened")
        if frame.get("kind") != "log.tail" or frame.get("version", 1) != 1:
            await self._refuse(
                cid, "this device cannot produce that kind of stream (it supports: " + ", ".join(KINDS) + ")"
            )
            return
        if not self._streaming_allowed():
            await self._refuse(cid, STREAMING_OFF)
            return
        requested_by = frame.get("requested_by_device")
        if requested_by is not None and not isinstance(requested_by, str):
            await self._refuse(cid, "the request is malformed")
            return
        if not self._remote_ok(requested_by):
            await self._refuse(cid, REMOTE_OFF)
            return
        if len(self._channels) >= MAX_CHANNELS:
            await self._refuse(cid, f"this device already streams {MAX_CHANNELS} logs; close one first")
            return
        try:
            spec = parse_spec(frame.get("params"))
            limits = Limits.parse(frame.get("limits"))
            lease = frame.get("lease_s", DEFAULT_LEASE_S)
            if isinstance(lease, bool) or not isinstance(lease, int) or not MIN_LEASE_S <= lease <= MAX_LEASE_S:
                raise ValueError("lease_s: must be a whole number from 5 to 600")
            values = self._values()
            redactor = build_redactor((values or {}).get("redactPatterns"), spec.redact_extra)
        except (ValueError, RedactError) as exc:
            await self._refuse(cid, f"this device refused the request: {exc}")
            return

        def refusal(real_path: str) -> str | None:
            """Asked on open and again on every poll: streaming on, Files plugin installed, folder allowed."""
            if not self._streaming_allowed():
                return STREAMING_OFF
            return strict_refusal(real_path, self._values(), "files.read", self._installed(), what="live log streaming")

        ch = _Channel(
            id=cid,
            path=spec.path,
            follow=spec.follow,
            lease_s=lease,
            last_frame=self._clock(),
            requested_by=requested_by,
            backlog_lines=spec.backlog_lines,
        )
        self._channels[cid] = ch
        reader = LogTailReader(spec, refusal=refusal, redactor=redactor, limits=limits)
        ch.task = asyncio.create_task(self._run(ch, reader, limits), name=f"channel:{cid}")

    # ------------------------------------------------------------------ update and close
    async def _update(self, cid: str, frame: dict[str, Any]) -> None:
        ch = self._channels.get(cid)
        if ch is None:
            return
        ch.last_frame = self._clock()
        patch = frame.get("patch")
        if not isinstance(patch, dict) or not patch:
            await self._emit(
                {
                    "type": "channel.event",
                    "channel_id": cid,
                    "kind": "updated",
                    "detail": "the change was refused: it is empty or malformed",
                }
            )
            return
        bad = sorted(k for k in patch if k not in UPDATABLE["log.tail"])
        if bad:
            await self._emit(
                {
                    "type": "channel.event",
                    "channel_id": cid,
                    "kind": "updated",
                    "detail": f"the change was refused: {', '.join(bad)} cannot be changed on a running stream",
                }
            )
            return
        value = patch.get("backlog_lines")
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_BACKLOG_LINES:
            await self._emit(
                {
                    "type": "channel.event",
                    "channel_id": cid,
                    "kind": "updated",
                    "detail": "the change was refused: backlog_lines must be a whole number from 0 to 1000",
                }
            )
            return
        ch.backlog_lines = value
        await self._emit({"type": "channel.event", "channel_id": cid, "kind": "updated", "detail": "updated"})

    async def _close(self, cid: str, why: str) -> None:
        ch = self._channels.pop(cid, None)
        if ch is None:
            return
        ch.closing = True
        logger.info("log tail of %s stopped (%s)", ch.path, why)
        task = ch.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def stop_all(self, why: str = "stopped") -> None:
        """The WebSocket dropped, or streaming was switched off: stop every reader now."""
        for cid in list(self._channels):
            await self._close(cid, why)

    # ------------------------------------------------------------------ the reader loop
    async def _emit(self, frame: dict[str, Any]) -> bool:
        try:
            await self._send(frame)
            return True
        except Exception:  # noqa: BLE001 - the socket is gone: the lease or stop_all ends the channel
            logger.debug("could not send a channel frame")
            return False

    async def _data(self, ch: _Channel, items: list[dict[str, Any]], dropped: int = 0, final: bool = False) -> bool:
        ch.batch += 1
        frame: dict[str, Any] = {
            "type": "channel.data",
            "channel_id": ch.id,
            "batch": ch.batch,
            "items": items,
            "dropped": dropped,
        }
        if final:
            frame["final"] = True
        return await self._emit(frame)

    async def _send_backlog(self, ch: _Channel, lines: list[str], final: bool) -> bool:
        now = self._wall()
        chunks: list[list[dict[str, Any]]] = [[]]
        size = 0
        for text in lines:
            item = {"text": text, "ts": now}
            item_size = len(text.encode("utf-8")) + 24
            if chunks[-1] and (len(chunks[-1]) >= BACKLOG_FRAME_ITEMS or size + item_size > BACKLOG_FRAME_BYTES):
                chunks.append([])
                size = 0
            chunks[-1].append(item)
            size += item_size
        for i, items in enumerate(chunks):
            if not await self._data(ch, items, final=final and i == len(chunks) - 1):
                return False
        return True

    async def _finish_with_error(self, ch: _Channel, reason: str) -> None:
        await self._refuse(ch.id, reason)
        self._channels.pop(ch.id, None)

    async def _run(self, ch: _Channel, reader: LogTailReader, limits: Limits) -> None:
        batcher = Batcher(limits)
        batch_s = limits.batch_ms / 1000.0
        try:
            first = await asyncio.to_thread(reader.backlog)
            if first.refused:
                await self._finish_with_error(ch, first.refused)
                return
            logger.info(
                "log tail of %s started by %s (%s)",
                ch.path,
                ch.requested_by or "outside this device",
                "follow" if ch.follow else "snapshot",
            )
            for kind, detail in first.events:
                await self._emit({"type": "channel.event", "channel_id": ch.id, "kind": kind, "detail": detail})
            if not ch.follow:
                if reader.missing:  # a snapshot of a missing file ends with a plain message
                    await self._finish_with_error(ch, "the log file does not exist")
                    return
                await self._send_backlog(ch, first.lines, final=True)
                self._channels.pop(ch.id, None)
                return
            if not await self._send_backlog(ch, first.lines, final=False):
                return
            last_flush = self._clock()
            missing_since: float | None = self._clock() if reader.missing else None
            while True:
                await asyncio.sleep(self._poll_s)
                now = self._clock()
                if now - ch.last_frame > ch.lease_s:
                    logger.info("log tail of %s stopped (the backend went quiet: lease expired)", ch.path)
                    self._channels.pop(ch.id, None)
                    return
                poll: Poll = await asyncio.to_thread(reader.poll)
                if poll.refused:
                    await self._finish_with_error(ch, poll.refused)
                    return
                for kind, detail in poll.events:
                    await self._emit({"type": "channel.event", "channel_id": ch.id, "kind": kind, "detail": detail})
                if reader.missing:
                    missing_since = missing_since if missing_since is not None else now
                    if now - missing_since > MISSING_GIVE_UP_S:
                        await self._finish_with_error(ch, "the log file has been missing for 30 seconds")
                        return
                else:
                    missing_since = None
                if poll.lines or poll.dropped:
                    batcher.add(poll.lines, self._wall(), poll.dropped)
                if batcher.pending() and now - last_flush >= batch_s:
                    items, dropped = batcher.take()
                    last_flush = now
                    if (items or dropped) and not await self._data(ch, items, dropped):
                        continue
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("channel %s failed", ch.id)  # never includes line content
            await self._finish_with_error(ch, "the reader failed on this device")

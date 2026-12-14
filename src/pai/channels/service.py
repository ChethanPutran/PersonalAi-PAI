"""ChannelService: the control plane of live channels (design sections 5, 7 and 9). Generic: it knows nothing about logs.

Owns the records, the state machine (one lock per channel serialises every transition), ownership, limits, the
per-channel ring buffer, subscribers, the source lease and the timers. Lines live ONLY in the bounded in-memory ring
buffer: never written to disk, never in a log line, a trace, an audit record or an error message.

Time is injectable (``clock``) and the timers run from ``tick()`` so tests drive them with a fake clock.
"""

from __future__ import annotations

import asyncio
import builtins
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from loguru import logger
from pydantic import ValidationError

from pai.config.models.channels import ChannelsConfig
from pai.files.placer import PathPlacementError, PathPlacer, place_path

from .kinds import ChannelKind, ItemError, KindRegistry, ParamError, default_registry
from .models import (
    CHANNEL_ID_RE,
    Channel,
    ChannelClose,
    ChannelData,
    ChannelEvent,
    ChannelKeepalive,
    ChannelLimits,
    ChannelOpen,
    ChannelState,
    Closed,
    CloseReason,
    DataOut,
    EventKind,
    EventOut,
    Hello,
    StateOut,
    new_channel_id,
)
from .ring import FutureSequence, ItemTooLarge, RingBuffer, replay_frames
from .state import InvalidTransition, Trigger, is_terminal, transition
from .tickets import TicketStore
from .transport import Subscriber

MAX_BATCH_JUMP = 10_000  # a device counts batches one by one: a bigger leap is a bug or an attack, not progress
MAX_KIND_REF_LEN = 80  # a kind reference is "name/version": a longer string from a device is junk
CLOSED_KEEP_S = 600.0  # a closed channel stays listed (and a snapshot readable) this long, then is forgotten

CLOSE_MESSAGES: dict[CloseReason, str] = {
    CloseReason.NO_SUBSCRIBERS: "nobody was watching, so the device stopped reading the file",
    CloseReason.USER_CLOSED: "you stopped this log",
    CloseReason.EXPIRED: "this log session ran out of time; start it again to continue",
    CloseReason.SERVER_STOPPING: "the server is stopping; start the log again when it is back",
    CloseReason.SERVER_RESTARTED: "the server restarted; start the log again",
    CloseReason.STREAMING_DISABLED: "log streaming was turned off on that device",
    CloseReason.SNAPSHOT_DONE: "this is the end of the saved log",
    CloseReason.TOO_SLOW: "you could not keep up with this log, so the connection was closed",
    CloseReason.LEASE_EXPIRED: "the device stopped hearing from the server and stopped reading",
    CloseReason.SOURCE_ERROR: "the device could not keep reading the file",
}


class ChannelError(Exception):
    """A refusal with plain words for the user and the HTTP status the API should answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class ChannelStore(Protocol):
    """Where channel RECORDS live. v1 keeps them in memory (design 7.1, option A); a database store is a drop-in."""

    def put(self, channel: Channel) -> None: ...
    def get(self, channel_id: str) -> Channel | None: ...
    def delete(self, channel_id: str) -> None: ...
    def all(self) -> list[Channel]: ...


class InMemoryChannelStore:
    def __init__(self) -> None:
        self._c: dict[str, Channel] = {}

    def put(self, channel: Channel) -> None:
        self._c[channel.id] = channel

    def get(self, channel_id: str) -> Channel | None:
        return self._c.get(channel_id)

    def delete(self, channel_id: str) -> None:
        self._c.pop(channel_id, None)

    def all(self) -> list[Channel]:
        return list(self._c.values())


class _Runtime:
    """Everything about one channel that is not its record: ring, subscribers, timers, counters."""

    def __init__(
        self,
        channel: Channel,
        ring: RingBuffer,
        *,
        follow: bool,
        limits: ChannelLimits,
        now: float,
        lease_s: int,
        requested_by: str | None,
        path: str | None,
        kind_ref: str,
    ) -> None:
        self.channel = channel
        self.ring = ring
        self.follow = follow
        self.limits = limits
        self.lease_s = lease_s
        self.requested_by = requested_by
        self.path = path
        self.kind_ref = kind_ref
        self.lock = asyncio.Lock()
        self.subscribers: list[Subscriber] = []
        self.last_batch = 0
        self.created = now
        self.open_deadline: float | None = None
        self.no_subscribers_since: float | None = None
        self.source_lost_at: float | None = None
        self.next_keepalive = now
        self.closed_at: float | None = None
        self.device_opened = False  # a channel.open was sent and not yet answered by a close
        self.bad_frames = 0  # counters only: never content
        self.rejected_items = 0
        self.failure_message: str | None = None  # plain words the device gave for refusing (shown as the close message)


Audit = Callable[..., Any]


class ChannelService:
    def __init__(
        self,
        *,
        devices: Any,
        config: ChannelsConfig | None = None,
        registry: KindRegistry | None = None,
        has_files_plugin: Callable[[str], Awaitable[bool]] | None = None,
        path_placer: PathPlacer | None = None,
        audit: Audit | None = None,
        store: ChannelStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._devices = devices
        self.cfg = config or ChannelsConfig()
        self.registry = registry or default_registry()
        self._has_files_plugin = has_files_plugin
        self._path_placer = path_placer
        self._audit = audit
        self._store: ChannelStore = store or InMemoryChannelStore()
        self._clock = clock
        self._wall = wall
        self._rt: dict[str, _Runtime] = {}
        self._device_kinds: dict[str, list[str]] = {}
        self._create_lock = asyncio.Lock()
        self.tickets = TicketStore(self.cfg.ticket_ttl_s, clock)
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    # ================================================================== lifecycle
    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="channels-timers")

    async def shutdown(self) -> None:
        """Close every channel (subscribers are told, devices stop reading) and stop the timers."""
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - shutdown must finish; the timer task only needed to stop
                logger.debug("channel timers: stopped with an error")
            self._task = None
        for rt in list(self._rt.values()):
            await self._trigger(rt, Trigger.SERVER_STOPPING)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - a timer bug must never end the timers
                logger.exception("channel timers: tick failed")

    # ================================================================== create / read / delete
    async def create(
        self,
        user_id: str,
        *,
        device_id: str,
        kind: str,
        params: Mapping[str, Any] | None = None,
        version: int | None = None,
        sink_supports: builtins.list[str] | None = None,
        source_device_id: str | None = None,
    ) -> dict[str, Any]:
        from pai.security.remote_access import remote_access_denial

        if not self.cfg.enabled:
            raise ChannelError("live channels are turned off on this server", 503)
        # 1. the device is the user's (someone else's or unknown = "not found")
        device = await self._devices.get(device_id) if device_id else None
        if device is None or getattr(device, "user_id", None) != user_id:
            raise ChannelError("device not found", 404)
        name = getattr(device, "name", None) or "that device"
        # 2. remote use (from outside the device) and the device being reachable
        denial = await remote_access_denial(
            self._devices, user_id=user_id, target_device_id=device_id, source_device_id=source_device_id, kind="invoke"
        )
        if denial is not None:
            self._denied(user_id, device_id, kind, denial.message)
            raise ChannelError(denial.message, 403)
        if not await self._devices.is_connected(device_id):
            raise ChannelError(f"{name} is offline: a live log needs the device to be online", 409)
        # 3. the kind, matched against what the device and the sink both support, then its parameters
        impl = self._pick_kind(kind, version, sink_supports, device_id, name)
        params = dict(params or {})
        if isinstance(params.get("path"), str):
            # "Downloads/app.log" -> the real path on that device, before the kind checks it is absolute
            try:
                params["path"] = await place_path(self._path_placer, device_id, params["path"])
            except PathPlacementError as exc:
                raise ChannelError(exc.problem.message, 400) from None
        try:
            clean = impl.validate_params(params)
        except ParamError as exc:
            raise ChannelError(str(exc), 400) from None
        path = impl.path_of(clean)
        # 4. Gate B: the owner's per-device switch (applies to every channel, whoever asks)
        if not getattr(device, "allow_log_streaming", False):
            msg = f"log streaming is turned off on {name}; turn it on in that device's settings"
            self._denied(user_id, device_id, impl.descriptor.ref, msg)
            raise ChannelError(msg, 409)
        # 5. the Files plugin on the source
        if self._has_files_plugin is not None and not await self._has_files_plugin(device_id):
            raise ChannelError(
                f"{name} does not have the Files plugin: reading a file needs it. "
                "Install and enable it there first (Plugins > Files).",
                409,
            )
        # 6. limits, then insert: atomic, so simultaneous creates respect the per-user limit
        async with self._create_lock:
            active = sum(
                1 for r in self._rt.values() if r.channel.user_id == user_id and not is_terminal(r.channel.state)
            )
            if active >= self.cfg.max_active_per_user:
                raise ChannelError(
                    f"you already have {self.cfg.max_active_per_user} live logs open; close one first", 409
                )
            now = self._clock()
            wall = self._wall()
            channel = Channel(
                id=new_channel_id(),
                user_id=user_id,
                device_id=device_id,
                kind=impl.descriptor.name,
                kind_version=impl.descriptor.version,
                params=clean,
                created_at=wall,
                updated_at=wall,
                expires_at=wall + timedelta(seconds=self.cfg.max_lifetime_s),
            )
            limits = ChannelLimits(
                max_line_bytes=self.cfg.max_line_bytes,
                max_lines_per_s=self.cfg.max_lines_per_s,
                max_bytes_per_s=self.cfg.max_bytes_per_s,
                batch_ms=self.cfg.batch_ms,
            )
            rt = _Runtime(
                channel,
                RingBuffer(self.cfg.ring_items, self.cfg.ring_bytes),
                follow=bool(clean.get("follow", True)),
                limits=limits,
                now=now,
                lease_s=self.cfg.lease_s,
                requested_by=source_device_id,
                path=path,
                kind_ref=impl.descriptor.ref,
            )
            self._rt[channel.id] = rt
            self._store.put(channel)
        self._record("opened", rt, "live channel requested")
        await self._push_state(rt)
        return self._view(rt)

    def _pick_kind(
        self, kind: str, version: int | None, sink_supports: builtins.list[str] | None, device_id: str, name: str
    ) -> ChannelKind:
        """The highest version of ``kind`` that the server, the device and the sink all support."""
        known = [d for d in self.registry.descriptors() if d.name == kind and (version is None or d.version == version)]
        if not known:
            raise ChannelError(f"unknown channel kind {kind!r}", 400)
        on_device = self._device_kinds.get(device_id)
        for d in sorted(known, key=lambda x: -x.version):
            if sink_supports is not None and d.ref not in sink_supports:
                continue
            if on_device is None or d.ref not in on_device:
                continue
            impl = self.registry.get(d.name, d.version)
            if impl is None:  # cannot happen: the descriptors come from this registry
                continue
            return impl
        if on_device is None or not any(d.ref in on_device for d in known):
            raise ChannelError(f"{name} does not support live {kind} channels yet: update PAI on that device", 409)
        raise ChannelError(f"this app cannot show {kind} channels that {name} can produce: update the app", 409)

    def get(self, user_id: str, channel_id: str) -> dict[str, Any]:
        return self._view(self._owned(user_id, channel_id))

    def list(
        self, user_id: str, *, device_id: str | None = None, active_only: bool = False
    ) -> builtins.list[dict[str, Any]]:
        out = []
        for rt in self._rt.values():
            c = rt.channel
            if c.user_id != user_id or (device_id and c.device_id != device_id):
                continue
            if active_only and is_terminal(c.state):
                continue
            out.append(self._view(rt))
        out.sort(key=lambda v: v["created_at"], reverse=True)
        return out

    async def delete(self, user_id: str, channel_id: str) -> dict[str, Any]:
        rt = self._owned(user_id, channel_id)
        await self._trigger(rt, Trigger.DELETE)
        return self._view(rt)

    def _owned(self, user_id: str, channel_id: str) -> _Runtime:
        rt = self._rt.get(channel_id) if isinstance(channel_id, str) and CHANNEL_ID_RE.match(channel_id) else None
        if rt is None or rt.channel.user_id != user_id:
            raise ChannelError("channel not found", 404)  # the same answer for "missing" and "not yours"
        return rt

    def _view(self, rt: _Runtime) -> dict[str, Any]:
        v = rt.channel.public()
        v.update(
            {
                "params": {k: val for k, val in rt.channel.params.items()},
                "follow": rt.follow,
                "subscribers": len(rt.subscribers),
                "latest_seq": rt.ring.latest_seq,
            }
        )
        return v

    # ================================================================== tickets and subscribers
    def ticket(self, user_id: str, channel_id: str) -> dict[str, Any]:
        rt = self._owned(user_id, channel_id)
        if is_terminal(rt.channel.state) and not rt.ring.latest_seq:
            raise ChannelError("this log is closed; start it again", 410)
        return {"ticket": self.tickets.issue(user_id, channel_id), "expires_in": int(self.cfg.ticket_ttl_s)}

    def redeem(self, ticket: str, channel_id: str) -> str | None:
        return self.tickets.redeem(ticket, channel_id)

    async def attach(self, user_id: str, channel_id: str, *, from_seq: int = 0) -> Subscriber:
        """Join as a subscriber: ``hello``, a replay from ``from_seq``, then live frames. The first attach on a
        ``requested`` channel starts the source, exactly once (under the channel lock)."""
        rt = self._owned(user_id, channel_id)
        async with rt.lock:
            sub = Subscriber(
                user_id,
                capacity=self.cfg.subscriber_queue,
                overflow_limit=self.cfg.slow_overflows,
                window_s=self.cfg.slow_window_s,
                clock=self._clock,
            )
            terminal = is_terminal(rt.channel.state)
            if not terminal and len(rt.subscribers) >= self.cfg.max_subscribers_per_channel:
                raise ChannelError(f"this log already has {self.cfg.max_subscribers_per_channel} viewers", 409)
            try:
                result = rt.ring.read_from(max(0, int(from_seq)))
            except FutureSequence:
                raise ChannelError("from_seq is ahead of this log", 400) from None
            except ValueError:
                raise ChannelError("from_seq must be 0 or more", 400) from None
            sub.push(
                Hello(
                    channel=rt.channel.public(),
                    kind=self.registry.get(rt.channel.kind, rt.channel.kind_version).descriptor.wire(),
                    oldest_seq=result.oldest_seq,
                    latest_seq=result.latest_seq,
                )
            )
            for f in replay_frames(result):
                sub.push(f)
            sub.push(StateOut(state=rt.channel.state, detail=""))
            if terminal:
                sub.push(
                    Closed(
                        reason=rt.channel.close_reason or CloseReason.SOURCE_ERROR,
                        message=CLOSE_MESSAGES.get(rt.channel.close_reason or CloseReason.SOURCE_ERROR, ""),
                    )
                )
                return sub
            rt.subscribers.append(sub)
            rt.no_subscribers_since = None
            if rt.channel.state == ChannelState.REQUESTED:
                await self._trigger_locked(rt, Trigger.ATTACH)
                await self._open_source(rt)
            return sub

    async def detach(self, channel_id: str, sub: Subscriber) -> None:
        rt = self._rt.get(channel_id)
        if rt is None:
            return
        async with rt.lock:
            if sub in rt.subscribers:
                rt.subscribers.remove(sub)
            if not rt.subscribers:
                rt.no_subscribers_since = self._clock()

    # ================================================================== the device
    def note_device_kinds(self, device_id: str, kinds: Any) -> None:
        """``agent_ready`` carries what the device can produce (``["log.tail/1"]``)."""
        if isinstance(kinds, list):
            self._device_kinds[device_id] = [k for k in kinds if isinstance(k, str) and len(k) < MAX_KIND_REF_LEN][:50]

    async def device_connected(self, device_id: str) -> None:
        """A device (re)connected: a channel waiting in ``source_lost`` re-opens from the latest line."""
        for rt in [r for r in self._rt.values() if r.channel.device_id == device_id]:
            async with rt.lock:
                if rt.channel.state == ChannelState.SOURCE_LOST and rt.follow:
                    if await self._trigger_locked(rt, Trigger.SOURCE_RETURNED):
                        await self._open_source(rt)

    async def device_disconnected(self, device_id: str) -> None:
        for rt in [r for r in self._rt.values() if r.channel.device_id == device_id]:
            async with rt.lock:
                rt.device_opened = False
                if rt.channel.state == ChannelState.LIVE:
                    rt.source_lost_at = self._clock()
                    await self._trigger_locked(rt, Trigger.SOURCE_LOST, detail="the device went offline")
                elif rt.channel.state == ChannelState.OPENING:
                    await self._fail_locked(rt, "the device went offline before it started reading")

    async def streaming_disabled(self, device_id: str) -> None:
        """Gate B was turned off: every channel on that device ends now."""
        for rt in [r for r in self._rt.values() if r.channel.device_id == device_id]:
            await self._trigger(rt, Trigger.SWITCH_OFF)

    async def on_device_frame(self, device_id: str, message: Mapping[str, Any]) -> None:
        """``channel.data`` / ``channel.event`` from a device. Anything wrong (unknown channel, another device's channel,
        malformed, out of order) is ignored and counted; it can never crash the service or touch another channel."""
        cid = message.get("channel_id")
        rt = self._rt.get(cid) if isinstance(cid, str) and CHANNEL_ID_RE.match(cid) else None
        if rt is None or rt.channel.device_id != device_id:
            logger.debug("channels: ignored a frame for an unknown channel from device {}", device_id)
            return
        try:
            frame = (
                ChannelData.model_validate(dict(message))
                if message.get("type") == "channel.data"
                else ChannelEvent.model_validate(dict(message))
                if message.get("type") == "channel.event"
                else None
            )
        except ValidationError:
            frame = None
        if frame is None:
            rt.bad_frames += 1
            logger.debug("channels: ignored a malformed frame for {}", cid)
            return
        async with rt.lock:
            if is_terminal(rt.channel.state) or rt.channel.state in (ChannelState.REQUESTED, ChannelState.SOURCE_LOST):
                return
            if isinstance(frame, ChannelEvent):
                await self._on_event(rt, frame)
            else:
                await self._on_data(rt, frame)

    async def _on_event(self, rt: _Runtime, ev: ChannelEvent) -> None:
        if rt.channel.state == ChannelState.OPENING:
            if ev.kind == EventKind.SOURCE_ERROR:  # the device refused: say why, in its plain words
                await self._fail_locked(rt, ev.detail or "the device could not open the file")
                return
            await self._trigger_locked(rt, Trigger.SOURCE_FIRST_FRAME)
        if ev.kind == EventKind.SOURCE_ERROR:  # a live channel the device ended itself
            self._broadcast(rt, EventOut(kind=ev.kind, detail=ev.detail))
            rt.failure_message = ev.detail or None
            await self._trigger_locked(rt, Trigger.SOURCE_ENDED, detail=ev.detail)
            return
        self._broadcast(rt, EventOut(kind=ev.kind, detail=ev.detail))

    async def _on_data(self, rt: _Runtime, frame: ChannelData) -> None:
        if frame.batch <= rt.last_batch:  # a repeat or an old batch: never appended twice
            return
        if frame.batch > rt.last_batch + MAX_BATCH_JUMP:  # would lock out every honest batch after it
            rt.bad_frames += 1
            return
        rt.last_batch = frame.batch
        if rt.channel.state == ChannelState.OPENING:
            await self._trigger_locked(rt, Trigger.SOURCE_FIRST_FRAME)
        impl = self.registry.get(rt.channel.kind, rt.channel.kind_version)
        good: list[dict[str, Any]] = []
        bad = 0
        for item in frame.items:
            try:
                good.append(impl.validate_item(item))
            except ItemError:
                bad += 1  # counted and dropped; the item itself is never logged
        rt.rejected_items += bad
        dropped = frame.dropped + bad
        try:
            appended = rt.ring.append(good, dropped)
        except ItemTooLarge:
            rt.rejected_items += len(good)
            appended = rt.ring.append([], dropped + len(good))
        if appended.first_seq is not None:
            self._broadcast(rt, DataOut(first_seq=appended.first_seq, items=good, dropped=dropped))
        if frame.final:
            await self._trigger_locked(rt, Trigger.SNAPSHOT_DONE)

    # ================================================================== state machine
    async def _trigger(self, rt: _Runtime, trigger: Trigger, *, detail: str = "") -> bool:
        async with rt.lock:
            return await self._trigger_locked(rt, trigger, detail=detail)

    async def _trigger_locked(self, rt: _Runtime, trigger: Trigger, *, detail: str = "") -> bool:
        """Apply one transition (the caller holds the channel lock). An invalid one is a no-op: late timers and hostile
        frames cannot put a channel in an impossible state."""
        c = rt.channel
        try:
            t = transition(c.state, trigger)
        except InvalidTransition:
            return False
        previous = c.state
        c.state, c.updated_at = t.state, self._wall()
        if t.reason is not None:
            c.close_reason = t.reason
        now = self._clock()
        if t.state == ChannelState.OPENING:
            rt.open_deadline = now + self.cfg.open_timeout_s
        if t.state == ChannelState.LIVE:
            rt.open_deadline = None
            rt.source_lost_at = None
        self._broadcast(rt, StateOut(state=c.state, detail=detail[:500]))
        if t.state == ChannelState.CLOSED:
            await self._finish(rt, previous)
        else:
            await self._push_state(rt)
        return True

    async def _fail_locked(self, rt: _Runtime, message: str) -> None:
        """``failed``: tell the user why in plain words, then close (the message is the delivery)."""
        rt.failure_message = message[:500]
        if not await self._trigger_locked(rt, Trigger.SOURCE_REFUSED, detail=message):
            return
        self._broadcast(rt, EventOut(kind=EventKind.SOURCE_ERROR, detail=message[:500]))
        await self._trigger_locked(rt, Trigger.FAILURE_DELIVERED, detail=message)

    async def _finish(self, rt: _Runtime, previous: ChannelState) -> None:
        c = rt.channel
        reason = c.close_reason or CloseReason.SOURCE_ERROR
        message = rt.failure_message if reason == CloseReason.SOURCE_ERROR else None
        message = message or CLOSE_MESSAGES[reason]
        rt.closed_at = self._clock()
        for sub in list(rt.subscribers):
            sub.push(Closed(reason=reason, message=message))
        rt.subscribers.clear()
        if rt.device_opened or previous in (ChannelState.OPENING, ChannelState.LIVE):
            await self._send_device(c.device_id, ChannelClose(channel_id=c.id, reason=reason))
        rt.device_opened = False
        self.tickets.revoke_channel(c.id)
        if reason != CloseReason.SNAPSHOT_DONE:  # a finished snapshot stays readable until it is forgotten
            rt.ring = RingBuffer(1, 1024)
        self._record("closed", rt, reason.value)
        await self._push_state(rt)

    async def _open_source(self, rt: _Runtime) -> None:
        c = rt.channel
        rt.last_batch = 0  # a new reader on the device counts its batches from 1 again
        frame = ChannelOpen(
            channel_id=c.id,
            kind=c.kind,
            version=c.kind_version,
            params=c.params,
            limits=rt.limits,
            lease_s=rt.lease_s,
            from_seq=rt.ring.latest_seq + 1 if rt.ring.latest_seq else 0,
            requested_by_device=rt.requested_by,
        )
        if await self._send_device(c.device_id, frame):
            rt.device_opened = True
            rt.next_keepalive = self._clock() + rt.lease_s / 3
        else:
            await self._fail_locked(rt, "could not reach the device")

    async def _send_device(self, device_id: str, frame: Any) -> bool:
        try:
            await self._devices.send(device_id, frame.model_dump(mode="json", exclude_none=True))
            return True
        except Exception as exc:  # noqa: BLE001 - an unreachable device is a normal condition, logged
            logger.debug("channels: could not reach device {}: {}", device_id, type(exc).__name__)
            return False

    # ================================================================== timers
    async def tick(self) -> None:
        """Run every timer once (called each second by ``start``; tests call it with a fake clock)."""
        now = self._clock()
        wall = self._wall()
        for rt in list(self._rt.values()):
            c = rt.channel
            if is_terminal(c.state):
                if rt.closed_at is not None and now - rt.closed_at >= CLOSED_KEEP_S:
                    self._rt.pop(c.id, None)
                    self._store.delete(c.id)
                continue
            async with rt.lock:
                if is_terminal(c.state):
                    continue
                if c.expires_at is not None and wall >= c.expires_at:
                    await self._trigger_locked(rt, Trigger.LIFETIME)
                elif c.state == ChannelState.REQUESTED and now - rt.created >= self.cfg.unattached_expiry_s:
                    await self._trigger_locked(rt, Trigger.UNATTACHED_TIMEOUT)
                elif c.state == ChannelState.OPENING and rt.open_deadline is not None and now >= rt.open_deadline:
                    await self._fail_locked(rt, "the device did not answer in time")
                elif (
                    c.state == ChannelState.SOURCE_LOST
                    and rt.source_lost_at is not None
                    and now - rt.source_lost_at >= self.cfg.source_grace_s
                ):
                    await self._trigger_locked(rt, Trigger.SOURCE_GRACE_EXPIRED)
                elif (
                    c.state == ChannelState.LIVE
                    and rt.follow
                    and not rt.subscribers
                    and rt.no_subscribers_since is not None
                    and now - rt.no_subscribers_since >= self.cfg.subscriber_grace_s
                ):
                    await self._trigger_locked(rt, Trigger.NO_SUBSCRIBERS_TIMEOUT)
                elif (
                    c.state in (ChannelState.OPENING, ChannelState.LIVE)
                    and rt.device_opened
                    and now >= rt.next_keepalive
                ):
                    rt.next_keepalive = now + rt.lease_s / 3
                    await self._send_device(c.device_id, ChannelKeepalive(channel_id=c.id))

    # ================================================================== helpers
    def _broadcast(self, rt: _Runtime, frame: Any) -> None:
        for sub in list(rt.subscribers):
            sub.push(frame)
            if sub.too_slow:
                rt.subscribers.remove(sub)
                if not rt.subscribers:
                    rt.no_subscribers_since = self._clock()

    async def _push_state(self, rt: _Runtime) -> None:
        """``{"type": "channel.state", "channel": {...}}`` to the owner's connected devices (state only, never data)."""
        try:
            frame = {"type": "channel.state", "channel": self._view(rt)}
            for d in await self._devices.list_devices(rt.channel.user_id):
                if await self._devices.is_connected(d.id):
                    await self._devices.send(d.id, frame)
        except Exception as exc:  # noqa: BLE001 - best effort, logged
            logger.debug("channel state push failed: {}", type(exc).__name__)

    def _record(self, what: str, rt: _Runtime, reason: str) -> None:
        """Audit: who, which device, which path. Never content."""
        if self._audit is None:
            return
        try:
            from pai.security.audit.models import AuditEventType

            event = AuditEventType.CHANNEL_OPENED if what == "opened" else AuditEventType.CHANNEL_CLOSED
            self._audit(
                event,
                user_id=rt.channel.user_id,
                device_id=rt.channel.device_id,
                allowed=True,
                reason=reason,
                metadata={"channel_id": rt.channel.id, "kind": rt.kind_ref, "path": rt.path},
            )
        except Exception as exc:  # noqa: BLE001 - best effort, logged
            logger.debug("channel audit failed: {}", type(exc).__name__)

    def _denied(self, user_id: str, device_id: str, kind_ref: str, reason: str) -> None:
        if self._audit is None:
            return
        try:
            from pai.security.audit.models import AuditEventType

            self._audit(
                AuditEventType.CHANNEL_DENIED,
                user_id=user_id,
                device_id=device_id,
                allowed=False,
                reason=reason,
                metadata={"kind": kind_ref},
            )
        except Exception as exc:  # noqa: BLE001 - best effort, logged
            logger.debug("channel audit failed: {}", type(exc).__name__)

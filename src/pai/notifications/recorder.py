"""Turns events the server already publishes into notification feed entries (design PAI-COM-011).

Subscribes to the event bus (approvals, DAG runs, device connect/disconnect, plugin operations) and wraps the push
notifier that watches, agents and transfers already call, so each of those also lands in the feed. Only acting
requests (a plan with at least one step that is not a ``chat.`` reply) are recorded; a plain chat answer is not news.
A device must stay disconnected ``device_offline_grace_seconds`` before "went offline" is recorded, and "back online"
is recorded only after such an entry.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from loguru import logger
from pydantic import BaseModel, Field

from pai.event_bus.events import EventType
from pai.notifications.feed import (
    NewNotification,
    NotificationFeed,
    NotificationKind,
    NotificationLevel,
    SubjectType,
)
from pai.planning.dag_models import NodeStatus
from pai_bus import Event

CHAT_PREFIX = "chat."
SCHEDULED_PREFIX = "schedule:"  # of the request id of a scheduled run
MAX_TRACKED_REQUESTS = 1000
MAX_TRACKED_TASK_TITLES = 2000
FAILED_PLUGIN_STATUS = "failed"


class _Request(BaseModel):
    """What the recorder remembers about one request while it runs."""

    user_id: str
    title: str | None = None
    acting: bool = False
    task_id: str | None = None
    failed: int = 0
    total: int = 0


class EventSource(Protocol):
    async def subscribe(self, event_type: Any, handler: Callable[[Event], Awaitable[None]]) -> str: ...

    async def unsubscribe(self, subscription_id: str) -> bool: ...


class DeviceNames(Protocol):
    async def list_devices(self, user_id: str) -> list[Any]: ...


class RecorderStats(BaseModel):
    recorded: int = 0
    failed: int = 0
    skipped: dict[str, int] = Field(default_factory=dict)


def _acting(capability: object) -> bool:
    return bool(capability) and not str(capability).startswith(CHAT_PREFIX)


class NotificationRecorder:
    """Bus subscriber that records feed entries."""

    PATTERNS: tuple[str, ...] = (
        EventType.TASK_CONFIRMATION_REQUESTED.value,
        EventType.TASK_CONFIRMATION_RESOLVED.value,
        EventType.DAG_STARTED.value,
        EventType.DAG_TASK_STARTED.value,
        EventType.DAG_TASK_FINISHED.value,
        EventType.SKILL_WAITING.value,
        EventType.DAG_COMPLETED.value,
        EventType.DAG_FAILED.value,
        EventType.DEVICE_CONNECTED.value,
        EventType.DEVICE_DISCONNECTED.value,
        EventType.PLUGIN_OPERATION.value,
    )

    def __init__(
        self,
        *,
        event_bus: EventSource,
        feed: NotificationFeed,
        devices: DeviceNames | None = None,
        offline_grace_seconds: float | None = None,
    ) -> None:
        self._bus, self._feed, self._devices = event_bus, feed, devices
        self._grace = float(
            feed.config.device_offline_grace_seconds if offline_grace_seconds is None else offline_grace_seconds
        )
        self._subs: list[str] = []
        self._requests: OrderedDict[str, _Request] = OrderedDict()
        self._titles: OrderedDict[str, str] = OrderedDict()  # task id -> step name, for approvals
        self._offline_timers: dict[str, asyncio.Task[None]] = {}
        self._offline_recorded: set[str] = set()
        self.stats = RecorderStats()

    async def start(self) -> None:
        if not self._feed.enabled:
            return
        for pattern in self.PATTERNS:
            self._subs.append(await self._bus.subscribe(pattern, self._on_event))

    async def stop(self) -> None:
        for sub_id in self._subs:
            try:
                await self._bus.unsubscribe(sub_id)
            except Exception as exc:  # noqa: BLE001 - shutdown: keep unsubscribing the rest
                logger.debug("notification recorder: unsubscribe {} failed: {}", sub_id, exc)
        self._subs.clear()
        for timer in self._offline_timers.values():
            timer.cancel()
        self._offline_timers.clear()

    # ------------------------------------------------------------------ dispatch
    async def _on_event(self, event: Event) -> None:
        name = getattr(event.event_type, "value", str(event.event_type))
        data = event.data or {}
        try:
            handler = self._handlers().get(name)
            if handler is not None:
                await handler(data)
        except Exception as exc:  # noqa: BLE001 - a feed failure must never break the bus
            self.stats.failed += 1
            logger.warning("notification recorder: {} failed: {}", name, exc)

    def _handlers(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[None]]]:
        return {
            EventType.TASK_CONFIRMATION_REQUESTED.value: self._on_confirmation,
            EventType.TASK_CONFIRMATION_RESOLVED.value: self._on_resolved,
            EventType.DAG_STARTED.value: self._on_dag_started,
            EventType.DAG_TASK_STARTED.value: self._on_step_started,
            EventType.DAG_TASK_FINISHED.value: self._on_step_finished,
            EventType.SKILL_WAITING.value: self._on_skill_waiting,
            EventType.DAG_COMPLETED.value: self._on_dag_finished,
            EventType.DAG_FAILED.value: self._on_dag_finished,
            EventType.DEVICE_CONNECTED.value: self._on_connected,
            EventType.DEVICE_DISCONNECTED.value: self._on_disconnected,
            EventType.PLUGIN_OPERATION.value: self._on_plugin_operation,
        }

    async def _record(self, entry: NewNotification, *, replace_request: bool = False) -> None:
        await self._feed.record(entry, replace_request=replace_request)
        self.stats.recorded += 1

    def _skip(self, reason: str) -> None:
        self.stats.skipped[reason] = self.stats.skipped.get(reason, 0) + 1

    # ------------------------------------------------------------------ approvals
    async def _on_confirmation(self, data: dict[str, Any]) -> None:
        user_id, task_id = data.get("user_id"), data.get("task_id")
        if not user_id or not task_id:
            self._skip("no_owner")
            return
        if data.get("further_round"):  # twenty files to delete are one entry, not twenty
            self._skip("further_round")
            return
        title = data.get("title") or self._titles.get(str(task_id)) or str(data.get("capability") or "A step")
        await self._record(
            NewNotification(
                user_id=str(user_id),
                kind=NotificationKind.APPROVAL_NEEDED,
                level=NotificationLevel.ATTENTION,
                title=f"{title} needs your approval",
                body="Waiting for you",
                subject_type=SubjectType.TASK,
                subject_id=str(task_id),
                task_id=str(task_id),
            )
        )

    async def _on_resolved(self, data: dict[str, Any]) -> None:
        if data.get("user_id") and data.get("task_id"):
            await self._feed.mark_subject_read(str(data["user_id"]), SubjectType.TASK, str(data["task_id"]))

    # ------------------------------------------------------------------ requests
    def _request(self, data: dict[str, Any]) -> _Request | None:
        rid, uid = data.get("request_id"), data.get("user_id")
        if not rid or not uid or str(rid).startswith(SCHEDULED_PREFIX):  # the scheduler says how its runs ended
            return None
        req = self._requests.get(str(rid))
        if req is None:
            req = self._requests[str(rid)] = _Request(user_id=str(uid))
            while len(self._requests) > MAX_TRACKED_REQUESTS:
                self._requests.popitem(last=False)
        else:
            self._requests.move_to_end(str(rid))
        return req

    async def _on_dag_started(self, data: dict[str, Any]) -> None:
        req = self._request(data)
        if req is None:
            return
        for step in data.get("steps") or []:
            if isinstance(step, dict) and _acting(step.get("capability")):
                req.acting = True
                req.title = req.title or (str(step.get("title")) if step.get("title") else None)

    async def _on_step_started(self, data: dict[str, Any]) -> None:
        if data.get("task_id") and data.get("title"):
            self._titles[str(data["task_id"])] = str(data["title"])
            while len(self._titles) > MAX_TRACKED_TASK_TITLES:
                self._titles.popitem(last=False)
        req = self._request(data)
        if req is not None and _acting(data.get("capability")):
            req.acting = True
            req.task_id = req.task_id or (str(data["task_id"]) if data.get("task_id") else None)
            req.title = req.title or (str(data["title"]) if data.get("title") else None)

    async def _on_step_finished(self, data: dict[str, Any]) -> None:
        req = self._request(data)
        if req is None or not _acting(data.get("capability")) or data.get("status") == NodeStatus.NOT_NEEDED:
            return
        req.acting = True
        req.task_id = req.task_id or (str(data["task_id"]) if data.get("task_id") else None)
        req.total += 1
        if data.get("status") in ("failed", "skipped"):
            req.failed += 1

    async def _on_skill_waiting(self, data: dict[str, Any]) -> None:
        """A skill stopped at a checkpoint: this replaces the "finished" entry of the steps before it."""
        rid, uid = data.get("request_id"), data.get("user_id")
        if not rid or not uid:
            self._skip("no_owner")
            return
        await self._record(
            NewNotification(
                user_id=str(uid),
                kind=NotificationKind.REQUEST_FINISHED,
                level=NotificationLevel.ATTENTION,
                title=f"{data.get('name') or 'Your skill'} is waiting for you",
                body=str(data.get("question") or ""),
                subject_type=SubjectType.REQUEST,
                subject_id=str(rid),
                request_id=str(rid),
            ),
            replace_request=True,
        )

    async def _on_dag_finished(self, data: dict[str, Any]) -> None:
        rid = data.get("request_id")
        req = self._requests.get(str(rid)) if rid else None
        if req is None or not req.acting:
            self._skip("not_acting")
            return
        failed = data.get("status") == "failed" or req.failed > 0
        title = req.title or "Your request"
        if failed:
            body = (
                f"{req.failed} of {req.total} steps did not finish. See what happened in Activity"
                if req.total
                else "It did not finish. See what happened in Activity"
            )
        else:
            body = "Finished. The result is ready in Activity"
        await self._record(
            NewNotification(
                user_id=req.user_id,
                kind=NotificationKind.REQUEST_FAILED if failed else NotificationKind.REQUEST_FINISHED,
                level=NotificationLevel.ERROR if failed else NotificationLevel.INFO,
                title=title,
                body=body,
                subject_type=SubjectType.REQUEST,
                subject_id=str(rid),
                request_id=str(rid),
                task_id=req.task_id,
            ),
            replace_request=True,
        )

    # ------------------------------------------------------------------ devices
    async def _device_name(self, user_id: str, device_id: str) -> str:
        if self._devices is not None:
            try:
                for d in await self._devices.list_devices(user_id):
                    if d.id == device_id:
                        return str(d.name)
            except Exception as exc:  # noqa: BLE001 - a name is cosmetic; fall back to a generic one
                logger.debug("notification recorder: no device name for {}: {}", device_id, exc)
        return "A device"

    async def _on_disconnected(self, data: dict[str, Any]) -> None:
        device_id, user_id = data.get("device_id"), data.get("user_id")
        if not device_id or not user_id:
            return
        did, uid = str(device_id), str(user_id)
        old = self._offline_timers.pop(did, None)
        if old is not None:
            old.cancel()
        self._offline_timers[did] = asyncio.create_task(self._offline_after_grace(uid, did), name=f"notify-off:{did}")

    async def _offline_after_grace(self, user_id: str, device_id: str) -> None:
        try:
            await asyncio.sleep(self._grace)
        except asyncio.CancelledError:
            return
        self._offline_timers.pop(device_id, None)
        try:
            name = await self._device_name(user_id, device_id)
            await self._record(
                NewNotification(
                    user_id=user_id,
                    kind=NotificationKind.DEVICE_OFFLINE,
                    level=NotificationLevel.ATTENTION,
                    title=f"{name} went offline",
                    body="Requests for it will wait until it is back",
                    subject_type=SubjectType.DEVICE,
                    subject_id=device_id,
                    device_id=device_id,
                )
            )
            self._offline_recorded.add(device_id)
        except Exception as exc:  # noqa: BLE001 - background timer: log, never raise into the loop
            self.stats.failed += 1
            logger.warning("notification recorder: offline entry for {} failed: {}", device_id, exc)

    async def _on_connected(self, data: dict[str, Any]) -> None:
        device_id, user_id = data.get("device_id"), data.get("user_id")
        if not device_id:
            return
        did = str(device_id)
        timer = self._offline_timers.pop(did, None)
        if timer is not None:
            timer.cancel()  # back within the grace time: nothing to say
        if did in self._offline_recorded and user_id:
            self._offline_recorded.discard(did)
            name = await self._device_name(str(user_id), did)
            await self._record(
                NewNotification(
                    user_id=str(user_id),
                    kind=NotificationKind.DEVICE_ONLINE,
                    level=NotificationLevel.INFO,
                    title=f"{name} is back online",
                    body="Waiting requests can run on it again",
                    subject_type=SubjectType.DEVICE,
                    subject_id=did,
                    device_id=did,
                )
            )

    # ------------------------------------------------------------------ plugins
    async def _on_plugin_operation(self, data: dict[str, Any]) -> None:
        if data.get("status") != FAILED_PLUGIN_STATUS or not data.get("user_id"):
            return
        error = data.get("error") or {}
        plugin, kind = str(data.get("plugin_id") or "A plugin"), str(data.get("kind") or "install")
        verb = "be removed" if kind == "uninstall" else "be installed"
        await self._record(
            NewNotification(
                user_id=str(data["user_id"]),
                kind=NotificationKind.PLUGIN_FAILED,
                level=NotificationLevel.ERROR,
                title=f"{plugin} could not {verb}",
                body=str(error.get("message") or "The device did not finish it"),
                subject_type=SubjectType.PLUGIN_OPERATION,
                subject_id=str(data.get("id") or "") or None,
                device_id=str(data["device_id"]) if data.get("device_id") else None,
            )
        )


class Notifier(Protocol):
    async def notify(self, user_id: str, title: str, body: str, data: dict[str, Any]) -> None: ...


_NOTIFY_KINDS: dict[str, tuple[NotificationKind, SubjectType, str]] = {
    "watch": (NotificationKind.WATCH, SubjectType.WATCH, "watch_id"),
    "agent": (NotificationKind.AGENT, SubjectType.AGENT, "agent_id"),
    "transfer": (NotificationKind.TRANSFER, SubjectType.TRANSFER, "transfer_id"),
    "schedule": (NotificationKind.SCHEDULE, SubjectType.SCHEDULE, "schedule_id"),
}
_BAD_EVENTS = {"failed", "stalled", "stuck", "lost", "error", "cancelled", "state"}  # agent "state" = it stopped
_ASKING_EVENTS = {"question"}
# An agent's push body quotes its own question or result (model text): the feed keeps a fixed line instead.
_FIXED_BODY = {NotificationKind.AGENT: "Open the agent to see it"}


class RecordingNotifier:
    """The push notifier watches, agents, transfers and schedules call, plus a feed entry for each notification.

    Titles and bodies here are written by those services (fixed phrases with names), never by a model."""

    def __init__(
        self,
        *,
        inner: Notifier | None,
        feed: NotificationFeed,
        watch_offers: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        """``watch_offers``: told about a watch's notification, to offer help with it (pai.suggestions)."""
        self._inner, self._feed, self._watch_offers = inner, feed, watch_offers

    async def notify(self, user_id: str, title: str, body: str, data: dict[str, Any]) -> None:
        kinds = _NOTIFY_KINDS.get(str(data.get("type")))
        if kinds is not None and self._feed.enabled:
            kind, subject, key = kinds
            event = str(data.get("event") or data.get("status") or "")
            level = (
                NotificationLevel.ERROR
                if event in _BAD_EVENTS
                else NotificationLevel.ATTENTION
                if event in _ASKING_EVENTS
                else NotificationLevel.INFO
            )
            try:
                await self._feed.record(
                    NewNotification(
                        user_id=user_id,
                        kind=kind,
                        level=level,
                        title=title,
                        body=_FIXED_BODY.get(kind, body),
                        subject_type=subject,
                        subject_id=str(data.get(key) or "") or None,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - the feed is best effort; the push still goes out
                logger.warning("notification feed: recording a {} notification failed: {}", kind.value, exc)
        if self._watch_offers is not None and data.get("type") == "watch":
            await self._watch_offers(user_id, data)
        if self._inner is not None:
            await self._inner.notify(user_id, title, body, data)

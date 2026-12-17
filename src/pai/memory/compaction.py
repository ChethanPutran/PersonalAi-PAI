"""What the user sees of the rolling conversation summary (PAI-MEM-008, "UI status").

When `SessionSummarizer` folds aged-out messages into the session summary it reports two moments: the fold STARTED (the
trigger was met and a model call is about to run) and how it ENDED (folded, rejected, failed, skipped). Each report is a
`CompactionEvent` pushed to the chat owner's connected devices as ``{"type": "chat.compaction", "compaction": ...}`` and
published on the event bus, from where the session's own chat status WebSocket (`WS /chat/{id}/stream`, owner only)
forwards it, so the app can show "Compacting earlier messages..." and then "Earlier messages summarized". The summary TEXT is never in it:
only counts, the session id, the phase and a time. `ChatContextState` is the same picture read back on demand (session
detail), for a client that reloads or has no socket (the web chat).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from loguru import logger
from pydantic import BaseModel

COMPACTION_FRAME_TYPE = "chat.compaction"


class CompactionPhase(StrEnum):
    """Where a fold is. ``started`` is the only non-final phase; the rest mirror `FoldResult.status` codes."""

    STARTED = "started"
    FOLDED = "folded"
    REJECTED = "rejected"
    FAILED = "failed"
    SKIPPED = "skipped"


TERMINAL_PHASES = frozenset(
    {CompactionPhase.FOLDED, CompactionPhase.REJECTED, CompactionPhase.FAILED, CompactionPhase.SKIPPED}
)


class CompactionEvent(BaseModel):
    """One step of one fold, as the owner's clients receive it. Never carries summary or message text."""

    session_id: str
    phase: CompactionPhase
    folded_messages: int = 0  # messages added to the summary by this fold (folded only)
    summarized_messages: int = 0  # messages the summary covers after this step
    at: datetime


class ChatContextState(BaseModel):
    """How much of a chat the model reads word for word and how much as a summary (GET /chat/sessions/{id})."""

    enabled: bool
    history_window: int  # the newest messages every prompt carries verbatim
    summarized_messages: int = 0  # older messages folded into the summary
    summary_updated_at: datetime | None = None
    compacting: bool = False  # a fold is running right now
    last_phase: CompactionPhase | None = None  # how the newest fold since the server started ended (null if none)


class CompactionSink(Protocol):
    """Receives each step of a fold for the chat's owner."""

    async def __call__(self, user_id: str, event: CompactionEvent) -> None: ...


class DeviceSender(Protocol):
    """The part of the device manager used to reach the owner's connected devices."""

    async def list_devices(self, user_id: str) -> list[Any]: ...

    async def is_connected(self, device_id: str) -> bool: ...

    async def send(self, device_id: str, message: dict[str, Any]) -> Any: ...


class CompactionPusher:
    """Pushes each `CompactionEvent` to the OWNER's connected devices only; best effort, never raises."""

    def __init__(self, devices: DeviceSender) -> None:
        self._devices = devices

    async def __call__(self, user_id: str, event: CompactionEvent) -> None:
        try:
            devices = await self._devices.list_devices(user_id)
        except Exception as exc:  # noqa: BLE001 - boundary: a status push must never break the fold
            logger.debug("compaction status: cannot list devices: {}", exc)
            return
        frame = {"type": COMPACTION_FRAME_TYPE, "compaction": event.model_dump(mode="json")}
        for device in devices:
            try:
                if await self._devices.is_connected(device.id):
                    await self._devices.send(device.id, frame)
            except Exception as exc:  # noqa: BLE001 - one dead socket must not stop the rest
                logger.debug("compaction status: push to {} failed: {}", device.id, exc)


class EventPublisher(Protocol):
    """The part of the event bus used to announce a fold."""

    async def publish(
        self, event_type: Any, data: dict[str, Any] | None = None, *, distributed: bool = True
    ) -> Any: ...


class CompactionBusPublisher:
    """Publishes each `CompactionEvent` as a local ``chat.compaction`` bus event for the session's chat status stream."""

    def __init__(self, bus: EventPublisher) -> None:
        self._bus = bus

    async def __call__(self, user_id: str, event: CompactionEvent) -> None:
        data = {"user_id": user_id, "session_id": event.session_id, "compaction": event.model_dump(mode="json")}
        try:
            await self._bus.publish(COMPACTION_FRAME_TYPE, data, distributed=False)
        except Exception as exc:  # noqa: BLE001 - boundary: a status event must never break the fold
            logger.debug("compaction status: bus publish failed: {}", exc)


class CompactionFanout:
    """Hands each event to several sinks in turn (device frames and the bus); each sink is best effort on its own."""

    def __init__(self, *sinks: CompactionSink) -> None:
        self._sinks = sinks

    async def __call__(self, user_id: str, event: CompactionEvent) -> None:
        for sink in self._sinks:
            await sink(user_id, event)

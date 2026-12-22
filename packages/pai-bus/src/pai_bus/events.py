"""The :class:`Event` and :class:`EventResponse` dataclasses carried by the event bus.

An event type is any dotted string (``task.created``); an application keeps its own names, for example in a ``StrEnum``
(a ``StrEnum`` member is a ``str``, so it can be published and subscribed to directly).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4


@dataclass(slots=True)
class Event:
    """
    One event published on the bus.

    `event_id`
        Unique identifier for this event.

    `event_type`
        Event subject/type.

    `data`
        Event payload.

    `source`
        Component that generated the event.

    `correlation_id`
        Used to associate related events, especially request/response flows.

    `timestamp`
        UTC creation time.
    """

    event_type: str
    data: dict[str, Any] = field(default_factory=dict)

    source: str | None = None
    correlation_id: str | None = None
    event_id: str = field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    # (trace id, span id) of the code that published it, so a slow or failing handler can be traced under that request.
    # Local only: never serialized.
    trace: tuple[str, str] | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the event into a JSON-compatible dictionary."""
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "data": self.data,
            "source": self.source,
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Event:
        """Create an Event from a serialized dictionary."""

        timestamp = payload.get("timestamp")

        if isinstance(timestamp, str):
            timestamp = datetime.fromisoformat(timestamp)

        if timestamp is None:
            timestamp = datetime.now(UTC)

        return cls(
            event_id=payload.get("event_id", str(uuid4())),
            event_type=str(payload.get("event_type") or payload.get("type")),
            data=dict(payload.get("data") or {}),
            source=payload.get("source"),
            correlation_id=payload.get("correlation_id"),
            timestamp=timestamp,
        )

    def to_json_dict(self) -> dict[str, Any]:
        """
        Alias intended for transport serialization.

        Kept separate from `to_dict()` so transport-specific serialization
        can evolve later without changing callers.
        """
        return self.to_dict()


@dataclass(slots=True)
class EventResponse:
    """
    Response associated with an event/request correlation ID.
    """

    correlation_id: str
    data: dict[str, Any] = field(default_factory=dict)
    source: str | None = None
    success: bool = True
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the response into a JSON-compatible dictionary."""
        return {
            "correlation_id": self.correlation_id,
            "data": self.data,
            "source": self.source,
            "success": self.success,
            "error": self.error,
        }

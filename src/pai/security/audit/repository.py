"""In-memory, bounded store of recent audit events."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import AuditEvent


class InMemoryAuditRepository:
    """Recent audit events in memory. Bounded: an always-on server must not grow without limit
    (older events are dropped; a durable sink belongs in a DB-backed repository)."""

    MAX_EVENTS = 10_000

    def __init__(self, max_events: int = MAX_EVENTS) -> None:
        self.events: list[AuditEvent] = []
        self.max_events = max_events

    def append(self, event: AuditEvent) -> None:
        self.events.append(event)
        if len(self.events) > self.max_events:
            del self.events[: len(self.events) - self.max_events]

    def query(self, limit: int = 100) -> list[AuditEvent]:
        return self.events[-limit:]

"""Planner events held back while a request may still turn out to be plain chat (speculative planning, PAI-ORCH-036).

When the fast router needs its model call to tell CHAT from ACT, the orchestrator plans at the same time instead of
after it. Until the router answers, whatever the planner would publish (``plan.created``, ``plan.rejected``,
``chat.status`` progress lines) waits here: on ACT it is published in its original order and later events go out
directly; on CHAT it is dropped, so the user never sees a status line about a plan that was thrown away.

The holder is set in a ``ContextVar`` inside the speculative planning task only, so no other request is affected.
"""

from __future__ import annotations

from collections.abc import Awaitable
from contextvars import ContextVar
from typing import Any, Protocol

from loguru import logger


class Publish(Protocol):
    """The real publish (``Lifecycle._publish`` of the planner)."""

    def __call__(
        self, event_type: str, data: dict[str, Any] | None = None, *, distributed: bool = False
    ) -> Awaitable[None]: ...


class HeldEvents:
    """Events of one speculative planner run: held, then released in order or dropped."""

    def __init__(self) -> None:
        self._events: list[tuple[str, dict[str, Any] | None, bool]] = []
        self.released = False
        self.dropped = False

    def hold(self, event_type: str, data: dict[str, Any] | None, distributed: bool) -> bool:
        """True when the event was kept (or swallowed after a drop); False = the caller publishes it now."""
        if self.released:
            return False
        if not self.dropped:
            self._events.append((event_type, data, distributed))
        return True

    async def release(self, publish: Publish) -> int:
        """Publish what was held, in order, then let later events through. Events held WHILE this drains are
        appended to the same queue, so the order is kept; ``released`` is set only once the queue is empty."""
        count = 0
        while self._events:
            event_type, data, distributed = self._events.pop(0)
            await publish(event_type, data, distributed=distributed)
            count += 1
        self.released = True
        return count

    def drop(self) -> int:
        """Forget what was held and swallow anything the cancelled run still publishes."""
        self.dropped = True
        count = len(self._events)
        self._events.clear()
        if count:
            logger.debug("speculative planning: dropped {} planner event(s) of a plan that was not used", count)
        return count


HELD_PLANNER_EVENTS: ContextVar[HeldEvents | None] = ContextVar("held_planner_events", default=None)

__all__ = ["HELD_PLANNER_EVENTS", "HeldEvents", "Publish"]

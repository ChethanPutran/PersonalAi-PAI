"""pai-bus: an async in-process publish/subscribe event bus with an optional NATS transport.

* :class:`EventBus` -- publish events on a bounded ``asyncio`` queue, subscribe with exact names, ``prefix.*`` or ``*``;
  a failing or slow handler never stops delivery and is recorded as a ``pai_trace`` span.
* :class:`Event` / :class:`EventResponse` -- what is delivered (JSON wire format for NATS).
* :class:`EventBusConfig` / :class:`NATSConfig` -- settings (pydantic).

Event names are plain dotted strings; an application keeps its own (for example a ``StrEnum``). Install ``pai-bus[nats]``
to fan events out across processes through NATS; without it the bus is local-only.
"""

from pai_bus.bus import EventBus, EventHandler, Subscription
from pai_bus.config import EventBusConfig, NATSConfig
from pai_bus.events import Event, EventResponse

__all__ = [
    "Event",
    "EventBus",
    "EventBusConfig",
    "EventHandler",
    "EventResponse",
    "NATSConfig",
    "Subscription",
]

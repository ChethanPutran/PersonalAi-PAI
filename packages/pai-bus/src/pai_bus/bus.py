"""In-process async pub/sub event bus with an optional NATS transport for cross-process delivery.

``nats-py`` is optional (``pip install pai-bus[nats]``): it is imported only when NATS is enabled in the config, and
without it the bus runs local-only.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pai_bus.config import EventBusConfig
from pai_bus.events import Event
from pai_trace.tracer import current_span_id, current_trace_id, get_tracer

if TYPE_CHECKING:
    from nats.aio.client import Client as NATSClient

logger = logging.getLogger(__name__)


EventHandler = Callable[
    [Event],
    Awaitable[None] | None,
]


@dataclass(slots=True)
class Subscription:
    """Represents a registered local event subscription."""

    subscription_id: str
    event_type: str
    handler: EventHandler


# Set by a bus's worker: every handler it calls runs in a context where this is that bus (see ``_enqueue_local``).
_DISPATCHING_BUS: contextvars.ContextVar[EventBus | None] = contextvars.ContextVar("pai_bus_dispatching", default=None)


class EventBus:
    """
    Asynchronous application event bus.

    Architecture:

        Publisher
            |
            v
        EventBus
         /    \
        /      \
    Local      NATS
    queue      transport
        |          |
        +----------+
             |
             v
        Local handlers

    NATS is optional. If NATS is unavailable, the bus continues operating
    in local-only mode.

    Important:
    Events received from NATS are marked as remote and are NOT republished
    to NATS, preventing an event loop/duplicate delivery.
    """

    def __init__(
        self,
        config: EventBusConfig,
    ) -> None:
        self.config = config
        self.nc: NATSClient | None = None

        self._event_queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=config.max_queue_size)

        self._subscriptions: dict[
            str,
            dict[str, Subscription],
        ] = defaultdict(dict)

        self._worker_task: asyncio.Task[None] | None = None
        self._parked_puts: set[asyncio.Task[None]] = set()

        self._running = False
        self._initialized = False

        self._response_queues: dict[
            str,
            asyncio.Queue[Event],
        ] = {}

        self._nats_subscription: Any = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """
        Initialize the event bus.

        NATS is optional. Failure to connect does not fail the event bus.
        """

        if self._initialized:
            return

        self._initialized = True

        if not self.config.nats_enabled:
            logger.info("EventBus initialized with NATS disabled")
            return

        if not self.config.nats.url:
            logger.info("EventBus initialized in local-only mode")
            return

        try:
            import nats
            from nats.errors import Error as NATSError
        except ImportError:
            logger.warning(
                "NATS is enabled but nats-py is not installed (pip install pai-bus[nats]); local-only EventBus"
            )
            return

        try:
            self.nc = await asyncio.wait_for(
                nats.connect(
                    self.config.nats.url,
                    allow_reconnect=True,
                    max_reconnect_attempts=3,
                    connect_timeout=1,
                ),
                timeout=2.0,
            )

            logger.info(
                "EventBus connected to NATS: %s",
                self.config.nats.url,
            )

        except (TimeoutError, NATSError, OSError) as exc:
            self.nc = None

            logger.warning(
                "NATS unavailable; using local-only EventBus: %s",
                exc,
            )

    async def start(self) -> None:
        """Start event processing."""

        if self._running:
            return

        if not self._initialized:
            await self.initialize()

        self._running = True

        self._worker_task = asyncio.create_task(
            self._process_events(),
            name="pai-event-bus-worker",
        )

        if self.nc:
            await self._start_nats_listener()

        logger.info("EventBus started")

    async def shutdown(self) -> None:
        """Gracefully stop the event bus."""

        if not self._running and not self._initialized:
            return

        self._running = False

        if self._worker_task:
            self._worker_task.cancel()

            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass

            self._worker_task = None

        for parked in list(self._parked_puts):
            parked.cancel()
        self._parked_puts.clear()

        if self.nc:
            try:
                await self.nc.drain()
            except Exception:
                logger.exception("Failed to drain NATS connection")

            self.nc = None

        self._subscriptions.clear()
        self._response_queues.clear()

        logger.info("EventBus stopped")

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------

    async def publish(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        source: str | None = None,
        correlation_id: str | None = None,
        distributed: bool = True,
    ) -> str:
        """
        Publish an event.

        ``event_type`` is any dotted name (``task.created``); a ``StrEnum`` member is kept as it is.
        The event is always processed locally.

        If NATS is enabled, it is additionally published to NATS.

        Returns:
            Event ID.
        """
        event = Event(
            event_type=event_type,
            data=data or {},
            source=source,
            correlation_id=correlation_id,
        )
        trace_id = current_trace_id()
        if trace_id:
            event.trace = (trace_id, current_span_id() or "root")

        await self._enqueue_local(event)

        if distributed and self.nc is not None:
            await self._publish_nats(event)

        logger.debug(
            "Published event %s (%s)",
            event.event_id,
            event.event_type,
        )

        return event.event_id

    async def _enqueue_local(self, event: Event) -> None:
        """Put an event into the local processing queue."""

        if _DISPATCHING_BUS.get() is self:
            # A handler runs on the single worker: waiting for room in a full queue would wait for ITSELF to drain it
            # (deadlock). Take room if there is some, else park the put in a task the worker does not wait for.
            try:
                self._event_queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning(
                    "EventBus queue full: event %s published from a handler is queued in the background",
                    event.event_type,
                )
                task = asyncio.create_task(self._event_queue.put(event))
                self._parked_puts.add(task)
                task.add_done_callback(self._parked_puts.discard)
            return
        await self._event_queue.put(event)

    async def _publish_nats(self, event: Event) -> None:
        """Publish an event to NATS."""

        if self.nc is None:
            return

        try:
            payload = json.dumps(
                event.to_dict(),
                default=str,
            ).encode("utf-8")

            await self.nc.publish(
                event.event_type,
                payload,
            )

        except Exception:
            logger.exception(
                "Failed to publish event to NATS: %s",
                event.event_type,
            )

    # ------------------------------------------------------------------
    # Subscription
    # ------------------------------------------------------------------

    async def subscribe(
        self,
        event_type: str | Enum,
        handler: EventHandler,
    ) -> str:
        """
        Register an event handler.

        Supported patterns:
            task.created  -> exact match
            task.*        -> every event under ``task.`` (any depth: ``task.a.b`` too)
            *             -> all events

        ``event_type`` may be a string or an enum member whose value is the name.
        """

        pattern = event_type.value if isinstance(event_type, Enum) else event_type

        if not isinstance(pattern, str) or not pattern:
            raise ValueError("event_type must be a non-empty string")

        # Only allow '*' as a complete segment.
        if "*" in pattern and pattern != "*":
            if not pattern.endswith(".*") or pattern.count("*") != 1:
                raise ValueError(f"Invalid event subscription pattern: {pattern}")

        subscription_id = str(uuid4())

        self._subscriptions[pattern][subscription_id] = Subscription(
            subscription_id=subscription_id,
            event_type=pattern,
            handler=handler,
        )

        logger.debug("Subscribed %s to %s", subscription_id, pattern)

        return subscription_id

    async def unsubscribe(
        self,
        subscription_id: str,
    ) -> bool:
        """Remove a subscription by ID."""

        for event_type, subscriptions in self._subscriptions.items():
            if subscription_id in subscriptions:
                del subscriptions[subscription_id]

                if not subscriptions:
                    self._subscriptions.pop(
                        event_type,
                        None,
                    )

                logger.debug(
                    "Unsubscribed %s",
                    subscription_id,
                )

                return True

        return False

    # ------------------------------------------------------------------
    # Event processing
    # ------------------------------------------------------------------

    async def _process_events(self) -> None:
        """Background local event dispatcher."""

        # Handlers run in tasks copied from this context: it marks "publishing from a handler of THIS bus".
        _DISPATCHING_BUS.set(self)

        while self._running:
            try:
                event = await self._event_queue.get()

                try:
                    await self._dispatch(event)
                finally:
                    self._event_queue.task_done()

            except asyncio.CancelledError:
                break

            except Exception:
                logger.exception("Unexpected EventBus processing error")

    async def _dispatch(self, event: Event) -> None:
        """Dispatch one event to matching subscribers."""

        handlers = self._get_handlers(event.event_type)

        if not handlers:
            logger.debug(
                "No handlers registered for %s",
                event.event_type,
            )
            return

        results = await asyncio.gather(
            *[
                self._safe_call_handler(
                    subscription,
                    event,
                )
                for subscription in handlers
            ],
            return_exceptions=True,
        )

        for result in results:
            if isinstance(result, Exception):
                logger.error(
                    "Event handler failed: %s",
                    result,
                )

        # Request/response support.
        if event.correlation_id:
            response_queue = self._response_queues.get(event.correlation_id)

            if response_queue:
                await response_queue.put(event)

    def _get_handlers(
        self,
        event_type: str,
    ) -> list[Subscription]:
        """Return exact and wildcard matching handlers."""

        handlers: dict[str, Subscription] = {}

        # Exact match.
        handlers.update(self._subscriptions.get(event_type, {}))

        # Global wildcard.
        handlers.update(self._subscriptions.get("*", {}))

        # Hierarchical wildcard.
        #
        # task.created       -> task.*
        # task.execution.completed -> task.execution.*
        parts = event_type.split(".")

        for i in range(1, len(parts)):
            wildcard = ".".join(parts[:i]) + ".*"

            handlers.update(self._subscriptions.get(wildcard, {}))

        return list(handlers.values())

    async def _safe_call_handler(
        self,
        subscription: Subscription,
        event: Event,
    ) -> None:
        """Execute a handler without allowing failures to kill dispatch."""

        started = time.time()
        error: str | None = None
        try:
            result = subscription.handler(event)

            if inspect.isawaitable(result):
                await result

        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            logger.exception(
                "Handler %s failed for event %s",
                subscription.subscription_id,
                event.event_type,
            )
        self._trace_handler(subscription, event, started, error)

    # A span per handler per event would be hundreds per request: only the ones worth reading are recorded.
    SLOW_HANDLER_MS = 250.0
    SLOW_QUEUE_MS = 1000.0

    def _trace_handler(self, subscription: Subscription, event: Event, started: float, error: str | None) -> None:
        """Record a handler that failed, ran slowly, or whose event sat in the queue, under the span that published it."""
        if event.trace is None:
            return
        end = time.time()
        duration_ms = (end - started) * 1000
        waited_ms = max(0.0, (started - event.timestamp.timestamp()) * 1000)
        if error is None and duration_ms < self.SLOW_HANDLER_MS and waited_ms < self.SLOW_QUEUE_MS:
            return
        handler = subscription.handler
        trace_id, parent_id = event.trace
        get_tracer().record_span(
            trace_id,
            "event_bus.handler",
            start=started,
            end=end,
            parent_span_id=parent_id,
            error=error,
            attributes={
                "event_type": str(event.event_type),
                "handler": getattr(handler, "__qualname__", type(handler).__name__),
                "subscription_id": subscription.subscription_id,
                "queue_wait_ms": round(waited_ms, 1),
                "reason": "failed" if error else "slow" if duration_ms >= self.SLOW_HANDLER_MS else "queued",
            },
        )

    # ------------------------------------------------------------------
    # NATS
    # ------------------------------------------------------------------

    async def _start_nats_listener(self) -> None:
        """Subscribe to distributed events."""

        if self.nc is None:
            return

        async def message_handler(msg: Any) -> None:
            try:
                payload = json.loads(msg.data.decode("utf-8"))

                event = Event.from_dict(payload)

                # IMPORTANT:
                # Do not republish this event to NATS.
                #
                # It has already originated from another process.
                await self._enqueue_local(event)

            except Exception:
                logger.exception("Failed to process NATS event")

        self._nats_subscription = await self.nc.subscribe(
            ">",
            cb=message_handler,
        )

        logger.info("NATS event listener started")

    # ------------------------------------------------------------------
    # Request / Response
    # ------------------------------------------------------------------

    async def emit_and_wait(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        source: str | None = None,
        timeout: float = 5.0,
        distributed: bool = True,
    ) -> list[Event]:
        """
        Publish an event and collect responses sharing its correlation ID.

        This is useful for things such as:

            execution.request
                -> executor
                -> execution.response

        The response handler should publish an event with the same
        correlation_id.
        """

        correlation_id = str(uuid4())

        response_queue: asyncio.Queue[Event] = asyncio.Queue()

        self._response_queues[correlation_id] = response_queue

        try:
            await self.publish(
                event_type,
                data,
                source=source,
                correlation_id=correlation_id,
                distributed=distributed,
            )

            responses: list[Event] = []

            while True:
                try:
                    response = await asyncio.wait_for(
                        response_queue.get(),
                        timeout=timeout,
                    )

                except TimeoutError:
                    break

                responses.append(response)

                # Give other responders a chance to respond.
                await asyncio.sleep(0)

            return responses

        finally:
            self._response_queues.pop(
                correlation_id,
                None,
            )

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        """Whether the event bus is currently running."""

        return self._running

    @property
    def distributed(self) -> bool:
        """Whether distributed NATS transport is available."""

        return self.nc is not None

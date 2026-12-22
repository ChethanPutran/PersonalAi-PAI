"""The event bus used the way another project would use it: subscribe, publish, wildcards, handler isolation, shutdown."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from enum import StrEnum

import pytest

from pai_bus import Event, EventBus, EventBusConfig, EventResponse
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer


class Topic(StrEnum):
    """An application's own event names."""

    ORDER_CREATED = "order.created"


@pytest.fixture
async def bus() -> AsyncIterator[EventBus]:
    b = EventBus(EventBusConfig())
    await b.start()
    yield b
    await b.shutdown()


async def _drain(bus: EventBus) -> None:
    await bus._event_queue.join()


async def test_exact_subscription_receives_the_event_with_its_data(bus: EventBus) -> None:
    got: list[Event] = []

    async def handler(event: Event) -> None:
        got.append(event)

    await bus.subscribe("order.created", handler)
    event_id = await bus.publish("order.created", {"id": 42}, source="shop")
    await bus.publish("order.deleted", {"id": 1})
    await _drain(bus)

    assert [e.event_id for e in got] == [event_id]
    assert got[0].data == {"id": 42} and got[0].source == "shop"


async def test_prefix_wildcard_matches_every_depth_and_star_matches_everything(bus: EventBus) -> None:
    prefix: list[str] = []
    everything: list[str] = []
    await bus.subscribe("order.*", lambda e: prefix.append(e.event_type))  # a sync handler works too
    await bus.subscribe("*", lambda e: everything.append(e.event_type))

    for name in ("order.created", "order.line.added", "user.login"):
        await bus.publish(name)
    await _drain(bus)

    assert prefix == ["order.created", "order.line.added"]
    assert everything == ["order.created", "order.line.added", "user.login"]


async def test_enum_members_are_accepted_as_names_and_kept(bus: EventBus) -> None:
    got: list[str] = []
    await bus.subscribe(Topic.ORDER_CREATED, lambda e: got.append(e.event_type))
    await bus.publish(Topic.ORDER_CREATED)
    await bus.publish("order.created")  # the plain string is the same name
    await _drain(bus)

    assert got == ["order.created", "order.created"]
    assert got[0] is Topic.ORDER_CREATED  # the bus does not convert names


@pytest.mark.parametrize("pattern", ["", "order*", "*.created", "order.*.x", "a.**"])
async def test_invalid_patterns_are_refused(bus: EventBus, pattern: str) -> None:
    with pytest.raises(ValueError):
        await bus.subscribe(pattern, lambda e: None)


async def test_a_failing_handler_does_not_stop_the_others(bus: EventBus) -> None:
    got: list[str] = []

    async def boom(event: Event) -> None:
        raise RuntimeError("broken handler")

    await bus.subscribe("job.done", boom)
    await bus.subscribe("job.done", lambda e: got.append("ok"))
    await bus.publish("job.done")
    await bus.publish("job.done")
    await _drain(bus)

    assert got == ["ok", "ok"]


async def test_unsubscribe_stops_delivery(bus: EventBus) -> None:
    got: list[str] = []
    sub_id = await bus.subscribe("a.b", lambda e: got.append(e.event_type))
    await bus.publish("a.b")
    await _drain(bus)
    assert await bus.unsubscribe(sub_id) is True
    assert await bus.unsubscribe(sub_id) is False
    await bus.publish("a.b")
    await _drain(bus)

    assert got == ["a.b"]


async def test_lifecycle_is_idempotent_and_shutdown_clears_subscriptions() -> None:
    bus = EventBus(EventBusConfig())
    assert not bus.is_running
    await bus.initialize()
    await bus.start()
    await bus.start()
    assert bus.is_running and not bus.distributed  # NATS is off by default
    await bus.subscribe("x.y", lambda e: None)

    await bus.shutdown()
    await bus.shutdown()
    assert not bus.is_running
    assert bus._subscriptions == {}


async def test_emit_and_wait_collects_responses_with_the_same_correlation_id(bus: EventBus) -> None:
    async def responder(event: Event) -> None:
        await bus.publish("calc.response", {"sum": sum(event.data["n"])}, correlation_id=event.correlation_id)

    await bus.subscribe("calc.request", responder)
    # A response is collected only when something subscribes to it (dispatch stops early for an event with no handler).
    await bus.subscribe("calc.response", lambda e: None)
    responses = await bus.emit_and_wait("calc.request", {"n": [1, 2]}, timeout=0.2)

    sums = [r.data["sum"] for r in responses if r.event_type == "calc.response"]
    assert sums == [3]


def test_event_round_trips_through_its_wire_format_without_the_trace() -> None:
    event = Event(event_type="a.b", data={"k": 1}, source="s", correlation_id="c", trace=("t", "s"))
    wire = event.to_dict()

    assert "trace" not in wire
    back = Event.from_dict(wire)
    assert (back.event_id, back.event_type, back.data, back.timestamp) == (
        event.event_id,
        "a.b",
        {"k": 1},
        event.timestamp,
    )
    assert back.trace is None
    assert EventResponse(correlation_id="c").to_dict()["success"] is True


async def test_a_failing_handler_is_a_span_under_the_publisher(bus: EventBus) -> None:
    before = get_tracer()
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    try:

        async def boom(event: Event) -> None:
            raise RuntimeError("no")

        await bus.subscribe("t.x", boom)
        tracer = get_tracer()
        with tracer.start_trace("run", trace_id="tr"):
            async with tracer.span("publisher") as parent:
                await bus.publish("t.x")
        await _drain(bus)
    finally:
        set_tracer(before)

    spans = [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name == "event_bus.handler"]
    assert len(spans) == 1
    assert spans[0].error == "RuntimeError: no" and spans[0].parent_span_id == parent.span_id


async def test_queue_is_bounded_by_the_config() -> None:
    bus = EventBus(EventBusConfig(max_queue_size=2))  # not started: nothing drains the queue
    await bus.publish("a")
    await bus.publish("b")
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(bus.publish("c"), timeout=0.05)


async def test_a_handler_can_republish_into_a_full_queue_without_deadlock() -> None:
    """ISS-0111: a handler runs on the one worker, so awaiting room in a full queue must not wait for itself."""
    bus = EventBus(EventBusConfig(max_queue_size=3))
    await bus.start()
    seen: list[str] = []
    release = asyncio.Event()

    async def republisher(event: Event) -> None:
        seen.append(event.event_type)
        if event.event_type == "a.start":
            await release.wait()  # let the queue fill up behind this handler
            for _ in range(5):
                await bus.publish("a.echo")

    await bus.subscribe("a.*", republisher)
    try:
        await bus.publish("a.start")
        await asyncio.sleep(0.05)  # the worker now holds a.start inside the handler
        for _ in range(3):
            await bus.publish("a.fill")
        release.set()
        await asyncio.wait_for(bus._event_queue.join(), timeout=2)
        await asyncio.sleep(0.05)
        await asyncio.wait_for(bus._event_queue.join(), timeout=2)
    finally:
        await bus.shutdown()
    assert seen.count("a.echo") == 5

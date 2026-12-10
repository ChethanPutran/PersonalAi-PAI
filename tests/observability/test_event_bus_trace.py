"""The event bus records only the handlers worth reading (failed, slow, or queued a long time), under the publishing span."""
import asyncio

import pytest

from pai.config.models.event_bus import EventBusConfig
from pai.event_bus.bus import EventBus
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture
def store():
    before, s = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(s))
    yield s
    set_tracer(before)


async def _bus():
    bus = EventBus(config=EventBusConfig())
    await bus.initialize(); await bus.start()
    bus.SLOW_HANDLER_MS = 40.0
    return bus


def _handler_spans(store):
    return [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name == "event_bus.handler"]


async def test_failed_and_slow_handlers_are_spans_under_the_publisher_and_fast_ones_are_not(store):
    bus = await _bus()
    async def ok(e): ...
    async def slow(e): await asyncio.sleep(0.08)
    async def boom(e): raise RuntimeError("handler broke")
    for h in (ok, slow, boom):
        await bus.subscribe("demo.event", h)
    tracer = get_tracer()
    with tracer.start_trace("run", trace_id="tr"):
        async with tracer.span("orchestrator.publish_demo") as parent:
            await bus.publish("demo.event", {"x": 1})
    await bus._event_queue.join()
    spans = {e.attributes["handler"].split(".")[-1]: e for e in _handler_spans(store)}
    assert set(spans) == {"slow", "boom"}                                     # `ok` is not worth a span
    assert spans["boom"].error == "RuntimeError: handler broke" and spans["boom"].attributes["reason"] == "failed"
    assert spans["slow"].attributes["reason"] == "slow" and spans["slow"].error is None
    assert all(e.parent_span_id == parent.span_id for e in spans.values())
    await bus.shutdown()


async def test_events_published_outside_a_trace_record_nothing_and_are_not_serialized_with_one(store):
    bus = await _bus()
    async def boom(e): raise RuntimeError("x")
    await bus.subscribe("demo.event", boom)
    await bus.publish("demo.event", {})
    await bus._event_queue.join()
    assert store.get_trace("tr") == []
    from pai.event_bus.events import Event
    ev = Event(event_type="a", trace=("t", "s"))
    assert "trace" not in ev.to_dict()
    await bus.shutdown()

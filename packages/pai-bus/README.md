# pai-bus

An async in-process publish/subscribe event bus, taken out of PAI so other projects can use it. It depends on `pydantic`
and [`pai-trace`](../pai-trace/README.md) (slow or failing handlers are recorded as spans), imports nothing from PAI (a
test enforces this), and can fan events out to other processes through NATS when the optional `nats` extra is installed.

- **Publish**: `await bus.publish("order.created", {...})` puts an `Event` on a bounded `asyncio.Queue` and returns its id.
  One worker takes events in order; the handlers of one event run concurrently.
- **Subscribe**: an exact name (`order.created`), a prefix wildcard (`order.*`, which matches every depth: `order.a.b`
  too) or `*` for everything. Handlers may be sync or async. A handler that raises is logged and never stops delivery to
  the others.
- **Tracing**: an event remembers the `pai_trace` span that published it; a handler that failed, ran longer than 250 ms or
  whose event waited more than 1 s in the queue is recorded as an `event_bus.handler` span under it.
- **NATS (optional)**: with `nats_enabled` and `pai-bus[nats]` installed, every published event is also sent to NATS
  (subject = event name) and every NATS message is delivered to local handlers. If NATS is unreachable, or `nats-py` is
  not installed, the bus stays local-only and start-up does not fail.
- **Request / response**: `emit_and_wait` publishes with a fresh `correlation_id` and collects the events published with
  the same id until `timeout` seconds pass without a new one.

## Install

```bash
# from a checkout of the PAI repository (pai-bus needs pai-trace, which is not on PyPI either)
uv add --editable ../PersonalAi-PAI/packages/pai-trace --editable ../PersonalAi-PAI/packages/pai-bus
# with NATS
uv add --editable "../PersonalAi-PAI/packages/pai-bus[nats]"
# or straight from git
uv add "pai-trace @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-trace" \
       "pai-bus[nats] @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-bus"
```

## Use

```python
from enum import StrEnum

from pai_bus import Event, EventBus, EventBusConfig


class Topic(StrEnum):  # your own event names; plain strings work too
    ORDER_CREATED = "order.created"


bus = EventBus(EventBusConfig(max_queue_size=1000))
await bus.start()  # initializes (connects to NATS if enabled) and starts the worker


async def on_order(event: Event) -> None:
    print(event.event_type, event.data)


sub_id = await bus.subscribe("order.*", on_order)
await bus.publish(Topic.ORDER_CREATED, {"id": 42}, source="shop")

await bus._event_queue.join()  # tests: wait until every queued event was handled
await bus.unsubscribe(sub_id)
await bus.shutdown()  # cancels the worker (queued events are dropped), drains NATS, clears subscriptions
```

Settings (`EventBusConfig`): `max_queue_size` (default 1000), `nats_enabled` (default false) and `nats.url`. The other
fields (`num_workers`, `max_reconnect_attempts`, `reconnect_time_wait`, `connect_timeout`, `drain_timeout`,
`nats.servers`) are accepted but not read yet: one worker, and fixed NATS timeouts (connect 1 s, 3 reconnect attempts).

The bus has the lifecycle methods `initialize()`, `start()` and `shutdown()` (all idempotent) and the properties
`is_running` and `distributed` (connected to NATS).

## Known limits

- With NATS on, a process also receives its own events back from the `>` subscription, so local handlers may see an
  event twice (PAI ISS-0110).
- One worker: a handler that awaits `publish` while the queue is full blocks delivery; keep handlers short and hand
  long work to a task.
- Ordering is per process only.

## Tests

```bash
.venv/bin/python -m pytest packages/pai-bus/tests -q
```

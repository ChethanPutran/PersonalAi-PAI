# Event Bus

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-002 |
| Title | Event bus: local queue, wildcard subscriptions, optional NATS |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented for local mode (used by every manager; covered only indirectly by tests); NATS mode Partially Implemented and untested |
| Owner | Communication |
| Created / Updated | 2026-12-11 / 2026-12-22 |
| Version | 1.1 |
| Related Documents | [sse_streaming.md](sse_streaming.md) (consumers: task event log, session SSE), [message_protocol.md](message_protocol.md), [06 executors](../06_executors/executor_architecture.md) (publishes `executor.*`) |
| Related ADRs | none yet |
| Implementation References | `packages/pai-bus/src/pai_bus/bus.py` (`EventBus`), `packages/pai-bus/src/pai_bus/events.py` (`Event`), `packages/pai-bus/src/pai_bus/config.py` (`EventBusConfig`, re-exported by `src/pai/config/models/event_bus.py`), `src/pai/event_bus/events.py` (`EventType`), `src/pai/common/manager.py` (`Manager._emit`), `src/pai/core/lifecycle.py`. Since 2026-12-22 the bus is the standalone `pai-bus` package: [pai_bus_package.md](pai_bus_package.md) (PAI-COM-012). Line numbers below refer to the code before the move |

## 2. Problem Statement

Managers must announce state changes (task created, device connected, plan failed, chat delta) without importing each other, and a few components
(the SSE streams, the task event log, the admin monitor) must observe them. Optionally several backend processes should see each other's events.

## 3. Goals and Non-Goals

### Goals
- Decoupled in-process pub/sub with exact, `prefix.*` and `*` subscriptions; a failing handler never stops delivery.
- Optional NATS fan-out that never prevents start-up when NATS is absent.
- Traceable: a slow or failing handler shows up under the span that published the event.

### Non-Goals
- Durable delivery or replay (the per-user task event log does that: [sse_streaming.md](sse_streaming.md)).
- Request/response RPC between managers (only `emit_and_wait`, unused).

## 4. Current Implementation

### 4.1 Model

`Event` (`events.py:101-171`, slotted dataclass): `event_type` (str), `data` (dict), `source`, `correlation_id`, `event_id` (uuid4), `timestamp` (UTC),
and `trace` = (trace id, span id), local only, never serialised. `to_dict`/`from_dict` are the NATS wire format. `EventType` is a `StrEnum` of ~70 built-in names grouped
task / memory / plugin / agent / device / execution / executor / plan / dag / chat / managed_server; `publish` accepts any string (since PAI-COM-012 every name is kept as given; before, a known name was turned into the `EventType` member).

### 4.2 Publishing and dispatch

- `publish(event_type, data, source=, correlation_id=, distributed=True)` builds the event, stamps the current trace/span, puts it on a bounded `asyncio.Queue` (`max_queue_size`, default 1000) with `await put` (`bus.py:268`), and, if connected to NATS and `distributed`, also publishes it to NATS with subject = the event type (`bus.py:251-255`, `270-291`).
- ONE worker task (`pai-event-bus-worker`, `_process_events`, `bus.py:367-386`) takes events in order. For each event it gathers all matching handlers concurrently (`asyncio.gather(..., return_exceptions=True)`), so events are processed **sequentially** while the handlers of one event run in parallel. A sync handler is called directly, an awaitable is awaited. `task_done()` is called in `finally`, so `await bus._event_queue.join()` is the supported way for tests to wait (CLAUDE.md "Tests: hot-loop tests").
- A handler exception is logged and traced (`event_bus.handler` span, only when failed, slower than 250 ms, or the event waited more than 1 s: `SLOW_HANDLER_MS`, `SLOW_QUEUE_MS`, `bus.py:483-502`); it never stops delivery to other handlers.
- Number of workers is fixed at one; `EventBusConfig.num_workers` is not read.

### 4.3 Subscriptions

`subscribe(pattern, handler) -> subscription_id`; `unsubscribe(id)`. A pattern is an exact name, `*` (everything) or `<prefix>.*`; any other use of `*` raises `ValueError` (`bus.py:317-323`). `_get_handlers` merges exact, `*`, and **every ancestor prefix** (`bus.py:446-453`): `task.a.b.c` matches `task.*` and `task.a.*` and `task.a.b.*`. The docstring says "one-level" (`bus.py:307`) but the implementation matches all depths (verified by running it: a `task.*` subscriber received `task.a.b.c`). Registered patterns that actually exist in the code base: `task.*`/`dag.*` (task event log publisher, session streams), `chat.status`, and per-feature exact names.

### 4.4 NATS (optional)

Off by default (`config.yaml: event_bus.nats_enabled: false`). When enabled `initialize()` connects with `connect_timeout=1`, `max_reconnect_attempts=3`, overall `wait_for 2.0 s` (hard-coded: `max_reconnect_attempts`, `reconnect_time_wait`, `connect_timeout`, `drain_timeout`, `servers` in `EventBusConfig` are not read); failure leaves the bus local-only. When connected, `start()` subscribes to the wildcard subject `>` and enqueues every message locally via `Event.from_dict` (`bus.py:508-538`). `shutdown()` cancels the worker (queued events are dropped), drains NATS and clears all subscriptions.

### 4.5 Request / response

`emit_and_wait` publishes with a fresh `correlation_id` and collects every dispatched event with that id until `timeout` seconds pass without a new one (always waits the full timeout once). It has no callers (grep `src/`). Because `_dispatch` pushes the event itself into the response queue when it has handlers (`bus.py:419-426`), the **request event is returned as a response** if anything subscribes to it (verified: one "response" with a subscriber and no responder). Responses only exist when the responder publishes with the same `correlation_id`.

## 5. Status with evidence

- Local queue, wildcard matching, handler isolation: Implemented. Behaviour confirmed by a scratch run on 2026-12-11 (multi-level wildcard match, `emit_and_wait` echo) and by the system-wide use (every manager); dedicated tests are only `tests/observability/test_event_bus_trace.py` and the leak tests (`tests/leaks`, not run here). No test for subscription pattern validation, wildcard depth, queue backpressure, shutdown dropping, or NATS.
- NATS: code read only; no test exercises it (`tests/task_events/test_task_events_jetstream.py` tests the separate JetStream log, and passed in the recorded run).
- Commands: `.venv/bin/python -m pytest tests/task_events -q -p no:cacheprovider` passed as part of the 469-test run in the [module README](README.md).

## 6. Claims in CLAUDE.md checked against the code

| CLAUDE.md says | Verdict |
|---|---|
| "Async pub/sub (local queue + optional NATS transport)" | Confirmed (`bus.py:82,107-153`) |
| "Hot-loop tests must wait for the event bus queue (`await bus._event_queue.join()`)" | Confirmed: `task_done()` is called per event (`bus.py:378`) |
| "Pub/Sub | asyncio queue + optional NATS" (tech stack) | Confirmed. Was: `import nats` at the top of `bus.py` made `nats-py` a hard dependency. Since PAI-COM-012 it is imported only when NATS is enabled (`pai-bus[nats]` extra) |

## 7. Known Limitations and Findings

1. **Possible duplicate delivery with NATS on (needs verification, no NATS server was used).** `publish` enqueues locally AND publishes to NATS; the same process then receives its own message on the `>` subscription and enqueues it again (`bus.py:249-255` vs `:520-526`). The comment "Do not republish" prevents a loop but there is no origin id check, so with `nats_enabled: true` every locally published event reaches local handlers twice. Also, `>` receives the JetStream task-log subjects (`pai.tasks.<user>`), whose JSON has no `event_type`, so `Event.from_dict` yields `event_type="None"` events (`events.py:163-166`). Needs a run against a real NATS to confirm.
2. **Backpressure can deadlock.** A handler runs on the only worker; if it `await publish(...)`es while the 1000-slot queue is full, it blocks on `put` and nothing drains the queue. Needs verification under load (no test). The session stream handler comment ("The bus awaits each handler and does not isolate slow ones", `api/routes/task_stream.py:62`) is the same underlying property: one slow handler delays every later event.
3. Wildcard docstring contradicts code (above); `EventBusConfig` has six unread fields; `emit_and_wait` is unused and returns the request event; `shutdown` drops queued events silently.
4. Events carry whatever the publisher passes in `data`; the bus performs no per-user filtering, so every consumer that exposes events to users must filter itself (the task log publisher drops events with no `user_id`: `orchestration/task_event_publisher.py:50-55`; the session stream filters by `session_id` after the ownership check).
5. Ordering is per process only; with NATS no cross-process order is defined.

## 8. Tests

`tests/observability/test_event_bus_trace.py`, `tests/task_events/*`, `tests/leaks/test_memory_growth.py`; used as fixtures in `tests/conftest.py`. Gaps are listed in section 5.

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-22 | 1.1 | Bus, `Event` and its settings moved to the standalone `pai-bus` package (PAI-COM-012); `EventType` stays in PAI; names no longer coerced to `EventType`; `nats` imported lazily | Owner wants the bus in other projects |

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0111 fixed (`packages/pai-bus`): a handler's publish into a full queue no longer waits for the worker it runs on (non-blocking put, parked in a background task when full); test `packages/pai-bus/tests/test_bus.py`.

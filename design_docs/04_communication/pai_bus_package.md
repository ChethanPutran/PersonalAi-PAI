# pai-bus: the event bus as a standalone package

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-012 |
| Title | pai-bus: the async in-process pub/sub event bus (optional NATS transport) as an installable package that imports nothing from PAI |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-bus/tests` and the backend test directories that use the bus) |
| Created / Updated | 2026-12-22 / 2026-12-22 |
| Version | 1.0 |
| Related | [event_bus.md](event_bus.md) (PAI-COM-002, behaviour of the bus), [sse_streaming.md](sse_streaming.md) (PAI-COM-008, per-user task event log), [pai_trace_package.md](../07_observability/pai_trace_package.md) (PAI-OBS-011, the same extraction for the tracer) |
| Implementation references | `packages/pai-bus/` (`pyproject.toml`, `README.md`, `src/pai_bus/{bus,events,config}.py`, `tests/`), `src/pai/event_bus/events.py` (`EventType`), `src/pai/event_bus/task_log.py`, `src/pai/config/models/event_bus.py` (re-export) |

## 2. Problem Statement

The event bus (`EventBus`, `Event`) is generic: named events on an `asyncio` queue, wildcard subscriptions, handler isolation,
optional NATS fan-out. The owner wants it in other projects. It lived in `src/pai/event_bus/` next to PAI's own event names,
read its settings from `pai.config.models.event_bus`, coerced every published name into PAI's `EventType`, and imported `nats`
at module level, so `nats-py` was a hard dependency even with NATS off.

## 3. Goals and Non-Goals

### Goals
- One installable package, `pai-bus` (import name `pai_bus`), depending only on `pydantic` and `pai-trace` (spans for slow or
  failing handlers); `nats-py` is the optional extra `pai-bus[nats]`.
- PAI keeps behaving as before: same delivery, wildcards, tracing, NATS behaviour and config schema.
- Event names belong to the application: the bus accepts any string (a `StrEnum` member is a string).

### Non-Goals
- Publishing to PyPI (it installs from the repository path or git, see the package README).
- Fixing the bus's known limitations (PAI-COM-002 section 7, ISS-0110): the move keeps behaviour unchanged.
- Moving the per-user task event log (section 4.3).

## 4. Current Implementation

### 4.1 What moved (`git mv`, history kept)
| From | To |
|---|---|
| `src/pai/event_bus/bus.py` | `packages/pai-bus/src/pai_bus/bus.py` (`EventBus`, `EventHandler`, `Subscription`) |
| `src/pai/event_bus/events.py` (`Event`, `EventResponse`) | `packages/pai-bus/src/pai_bus/events.py` |
| `src/pai/config/models/event_bus.py` | `packages/pai-bus/src/pai_bus/config.py` (`EventBusConfig`, `NATSConfig`) |

`pai_bus/__init__.py` exports `EventBus`, `Event`, `EventResponse`, `EventHandler`, `Subscription`, `EventBusConfig`,
`NATSConfig`.

### 4.2 Ties removed
| Tie | Change |
|---|---|
| `publish` turned a plain string into PAI's `EventType` when it was a known name | removed: the name is kept as given (a `StrEnum` member stays a member, a string stays a string). Equality, hashing, `str()`, JSON and NATS subjects are the same for both, and no consumer reads `.value`/`.name` of a bus event's type (checked with grep) |
| `subscribe` read `.value` only of an `EventType` | reads `.value` of any `Enum` member, so another application's enum works too |
| `import nats` at module level | imported inside `initialize()` only when `nats_enabled` and a URL are set; without `nats-py` the bus logs a warning and stays local-only (a test hides `nats` and runs the bus) |
| settings model in `pai.config.models.event_bus` | lives in `pai_bus.config`; `pai.config.models.event_bus` re-exports `EventBusConfig` and `NATSConfig`, so `Config.event_bus` and `pai-validate-config` are unchanged |

The bus keeps the stdlib `logging` module (a library should not configure loguru); PAI's `pai_trace` logging setup already
routes stdlib records into loguru.

### 4.3 PAI side (what stayed, and why)
- `src/pai/event_bus/events.py`: `EventType`, PAI's ~70 event names (task, dag, plan, device, plugin, chat, ...). PAI code
  imports `EventType` from here and `EventBus` / `Event` / `EventBusConfig` straight from `pai_bus` (no forwarding modules).
- `src/pai/event_bus/task_log.py`: the per-user task event log behind `GET /tasks/events` (memory ring buffer and JetStream,
  PAI-COM-008). It does not use the bus at all; it is built around PAI's per-user task stream (`UserTaskEvent`, resync rules
  for the app's SSE reconnects) and configured by PAI's `task_events:` section (`TaskEventsConfig`, `JetStreamLogConfig`,
  defaults `PAI_TASK_EVENTS` / `pai.tasks`). PAI therefore still depends on `nats-py` directly (root `pyproject.toml` keeps
  `nats-py==2.8.0` next to `pai-bus[nats]`). It could later become a generic "per-key replayable log" in `pai-bus`, but
  that needs renaming its public types and is not done here.
- Lifecycle: `EventBus` still has `initialize()`, `start()`, `shutdown()`; it does not import `pai.core.lifecycle`. It has no
  `is_initialized()`: `TaskManager` reads it through `getattr(..., lambda: True)`, and adding one would change when that
  check raises, so it was left out.

### 4.4 Build and tooling
uv workspace member (`[tool.uv.workspace]`, `[tool.uv.sources]`), backend dependency `pai-bus[nats]`, `uv.lock` (`uv lock`);
pytest `pythonpath` includes `packages/pai-bus/src`; `known-first-party` includes `pai_bus`; CI installs `./packages/pai-bus`
wherever it installs `./packages/pai-trace` (tests with the `nats` extra and in the cache key, code-standards, versions,
plugin-manifests, release-plugin); `docker/Dockerfile.backend` copies its pyproject, README and sources (build and final
stage); ruff, format-new, mypy and bandit cover it; `scripts/run_tests_parallel.py` runs `packages/pai-bus/tests`.

## 8. Implementation Status

Implemented on branch `refactor/pai-bus-package`.

## 9. Testing and Validation

- `.venv/bin/python -m pytest packages/pai-bus/tests -q`: no module imports `pai` / `pai_device` / `pai_update` (AST check and a
  clean subprocess import); the bus imports, starts and delivers with `nats` hidden and `nats_enabled: true`; exact, `prefix.*`
  (every depth) and `*` subscriptions; enum names kept as given; invalid patterns refused; a failing handler does not stop the
  others; unsubscribe; idempotent lifecycle and shutdown clearing subscriptions; `emit_and_wait`; the wire format without the
  local trace; a failing handler recorded as a span under the publisher; the bounded queue.
- PAI test directories that use the bus, unchanged except for imports: `tests/observability/test_event_bus_trace.py`,
  `tests/task_events`, `tests/alerts`, `tests/common`, `tests/integration`, `tests/scheduler`, `tests/devices`, `tests/config`
  and others (numbers in the PR).

## 10. Known Limitations and Future Work

- Behaviour is unchanged, so PAI-COM-002's findings still apply: duplicate delivery with NATS on (ISS-0110), a full queue can
  block a handler that publishes, six `EventBusConfig` fields are not read, `emit_and_wait` returns the request event when it
  has a subscriber and collects a response only when something subscribes to the response's name.
- The task event log stays in PAI (section 4.3).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-22 | 1.0 | Initial document | Owner wants the event bus in other projects |

## 12. References

`packages/pai-bus/README.md`, [event_bus.md](event_bus.md), [pai_trace_package.md](../07_observability/pai_trace_package.md).

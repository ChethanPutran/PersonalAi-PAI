# Lifecycle protocol and the Manager pattern

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-003 |
| Title | `Lifecycle`, `Manager`, batch helpers, `SessionManager` and the shared enums |
| Module | [00 Project foundation](README.md) |
| Status | Approved (as built), with unused parts noted |
| Implementation status | Implemented (core) / dead code (batch helpers). Verified: `tests/common` 108 tests passed 2026-12-11; no tests target `Manager`, `Lifecycle` helpers or `SessionManager` directly |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [project_layout_and_tooling](project_layout_and_tooling.md), [capability routing](../01_orchestration/capability_routing.md) |
| Implementation references | `src/pai/core/lifecycle.py`, `src/pai/common/manager.py`, `src/pai/session/manager.py`, `src/pai/common/enums/`, `src/pai/common/task_controls.py` |

## 2. Problem

Dozens of long-lived components must start and stop uniformly, publish events without stalling their hot path, and optionally hold database sessions.

## 3. Current implementation

**`Lifecycle`** (`core/lifecycle.py`): an ABC (CLAUDE.md calls it a protocol; it is `abc.ABC`, with `Protocol` imported but unused) with abstract async `initialize()`, async `shutdown()`, sync `is_initialized()`, a `name`,
and two event helpers:
- `_publish(event_type, data, distributed=False)`: awaited; a no-op without a bus; logs, never raises.
- `_emit(...)`: fire-and-forget; creates a task, keeps it in a per-instance set (the class-level set was a leak and was fixed), the task publishes with a 100 ms timeout, and drops on a full queue or no loop. `drain_emits(timeout)` waits for or cancels them.

**`Manager(Lifecycle)`** (`common/manager.py`): subclasses override `_on_initialize` / `_on_shutdown`, not the public methods. `initialize()` is idempotent and double-checked under an `asyncio.Lock` (flag set only after the hook succeeds, so a failed init can be retried);
`shutdown()` is a no-op if not initialised, runs the hook, drains emits (0.5 s) in `finally` and resets the flag even when the hook raised. `_ensure_initialized()` is the lazy entry; `session()` yields a commit/rollback/close session and raises
if the manager had no `session_factory`; `_with_session(fn)` returns `None` without one; `get_status()` returns name/initialized/has_session. The constructor takes `event_bus` and `session_factory` (and swallows extra kwargs).

**`SessionManager(Lifecycle)`** (`session/manager.py`): wraps a session factory: `session()` (async context manager, commit on success, rollback on error, always close), `factory()` and `get_session()` (raw session, caller commits). Its
`initialize()`/`shutdown()` are plain `def`, not `async def` as the ABC declares, so `await manager.initialize()` would fail; nothing awaits them (it is held in `app_context.py:479` and passed to nothing that initialises it).

**Batch helpers** (`core/lifecycle.py`): `require_initialized(**components)`, `require_conforms(**components)`, `initialize_all(timeout=10, **components)` (declaration order, first failure stops, timeout raises) and
`shutdown_all(timeout=5, **components)` (never raises, returns failures). **No code in `src/` or `tests/` calls any of them** (`grep -rn "initialize_all|require_initialized|require_conforms"` finds only `ExecutorManager`'s own method of that name).

**Shared enums** (`common/enums/`): wire-protocol enums for device frames (`DevicePlatform`, `DeviceArchitecture`, `DeviceType`, `DeviceMessageType`, `DeviceControlOp`, `DeviceOpStatus`, `TASK_EVENT_TYPES`) with tolerant `_missing_` aliases (e.g. `mobile` -> `phone`, `aarch64` -> `arm64`);
security vocabulary (`Role`, `PrincipalType`, `Origin`, `PolicySubject`, `ConsentScope` with `rank`, `RiskLevel`, `PermissionResource`, `PermissionAction`); `LLMProviderName` and `LLMModel` (any non-empty string is accepted as a dynamic member: gateways serve changing model ids); `TimeZones`.
`common/task_controls.py` defines `TaskControls` (`pause`, `CancelMode`), declared by the capability, never by LLM output. `common/constants.py` is an empty file. `tests/common/test_enum_serialization.py` (96 tests) pins the enum wire values.

## 4. CLAUDE.md claims checked

| Claim | Result | Evidence |
|---|---|---|
| "Every long-lived component implements initialize/shutdown/is_initialized" (Lifecycle Protocol) | Confirmed as a convention; the type is an ABC, not a Protocol | `lifecycle.py:32,41` |
| "Batch helpers: `initialize_all(components)`, `shutdown_all(components)`" | **Unused**: defined, signature takes `**components` and a timeout, never called | grep above |
| Manager: "Automatic session factory and event bus integration; `_on_initialize()` / `_on_shutdown()` hooks" | Confirmed | `manager.py:52-122` |

## 5. Known limitations

- `SessionManager` violates the `Lifecycle` signature (sync methods).
- `Manager.__init__` accepts and ignores `**kwargs`, which hides misspelt constructor arguments.
- `_publish`/`_emit` are best-effort by design: events can be lost on a full queue (the docstring tells callers to use a DB write if they need delivery).
- The docstring of `lifecycle.py` lists conforming components (CapabilityRouter "after migration in the previous answer", EventBus "add the three methods") that read like drafting notes.
- No unit tests for `Manager` idempotency, the lock, `shutdown` after a failing hook, or `_emit` drops.

## 6. Tests

`tests/common/test_enum_serialization.py` (96), `tests/common/test_provider_contract.py` (12). Manager behaviour is exercised indirectly by component tests across the suite (not run here).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0071 fixed: the unused `initialize_all` / `shutdown_all` helpers are removed from `core/lifecycle.py`; CLAUDE.md describes the orchestrator's own start/stop order.

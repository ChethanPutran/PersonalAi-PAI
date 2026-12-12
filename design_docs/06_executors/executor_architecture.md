# Executor Architecture

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-EXE-001 |
| Title | Executor architecture: manager, scheduler, base contract and result normalisation |
| Module | [06 Executors](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (core path Verified by tests run 2026-12-11; queue API and config are unused, see section 10) |
| Owner | Executors |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [device_executor_protocol.md](device_executor_protocol.md), [builtin_and_server_executors.md](builtin_and_server_executors.md), [01 Orchestration: capability routing](../01_orchestration/capability_routing.md), [03 Device management: remote execution](../03_device_management/remote_execution.md), [event bus](../04_communication/event_bus.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/executors/{base,manager,scheduler,models,__init__}.py`, `src/pai/app_context.py:225-300`, `src/pai/tasks/manager.py` (`schedule_task` call near line 1167, `cancel` 1346, `pause` 1414), `src/pai/config/models/executor.py` |

## 2. Problem Statement

The router decides WHICH executor id a capability goes to (`device_executor`, `server_executor`, `builtin_executor`); something has to
own the registry of executors, start and stop them, run one task on the chosen one, and hand `TaskManager` one result type whatever
the executor returns. That is this package.

## 3. Goals and Non-Goals

### Goals
- One registry and lifecycle for executors; one `schedule_task(task, executor_id) -> TaskResult` entry point.
- Executors may return a `TaskResult` or an old-style status dict; the boundary normalises it.
- A uniform pause / resume / cancel surface with an honest boolean ("acknowledged or not").

### Non-Goals
- Choosing the executor or device (see [capability routing](../01_orchestration/capability_routing.md)).
- Retry / backoff / deadlines (`TaskManager`, module 01).
- Device-side sandboxing: `device/src/pai_device/sandbox/` is not used by any executor (see [03 device agent package](../03_device_management/device_agent_package.md)).

## 4. Current Implementation

### 4.1 Components

| Class | File | Role |
|---|---|---|
| `BaseExecutor` (ABC) | `executors/base.py` | `name`, `executor_id`, `initialize/start/stop/shutdown`, `is_available()` (= running), `execute_task(task)` (abstract), `invoke(device_id, capability, parameters, timeout)` (abstract, see below), `pause_task/resume_task/cancel_task` (default `False`), class flag `supports_control_ack` (default `False`, `base.py:84`) |
| `ExecutorManager(Manager)` | `executors/manager.py` | Dict registry by `name`; `register` (duplicate name raises `ValueError`), `unregister`, `get`, `require`, `list`, `names`; lifecycle `_on_initialize`, `start_all`, `stop_all`, `shutdown_all`; delegates `pause_task/resume_task/cancel_task(executor_id, task_id)` swallowing exceptions into `False`; `deliver_result(request_id, payload)` |
| `ExecutorScheduler` | `executors/scheduler.py` | Registers the two default executors (`ServerExecutor`, `DeviceExecutor`); `schedule_task`; `_as_task_result`; `list_executors`; a queue API (unused) |
| `ExecutionResult`, `ScheduleResult` and their status enums | `executors/models.py` | Pydantic models imported once (`base.py:16`) and used nowhere |

Executors registered at start-up: `server_executor` and `device_executor` by `ExecutorScheduler._register_default_executors`
(`scheduler.py:71-73`) and `builtin_executor` by `app_context.py:296-297`. The three names are the ids the router emits
(`capability_router.py:45-46`, `builtin_capabilities.py:71`). Registration order (server, device, builtin) is also the order
`ExecutorManager.deliver_result` would ask them.

### 4.2 Lifecycle

`ExecutorScheduler.initialize()` calls `manager.initialize()` (each executor's `initialize()` under a **5 s** `wait_for`; a timeout or exception
emits `EXECUTOR_FAILED` and the executor is skipped, `manager.py:198-243`) and then `start()` -> `manager.start_all()` (5 s per executor,
skipping uninitialised ones). `stop()`/`shutdown()` stop and shut every executor down. Lifecycle events are published on the
[event bus](../04_communication/event_bus.md): `executor.registered|unregistered|started|stopped|failed`.

### 4.3 `schedule_task` (the only dispatch path)

`TaskManager` calls `scheduler.schedule_task(task=..., executor_id=task.executor_id)` inside `_run_pausable` (`tasks/manager.py:1165-1172`).
`schedule_task` (`scheduler.py:127-177`):

1. raises `RuntimeError("ExecutorScheduler is not running")` if stopped, `SchedulerError` for a missing id, unknown executor or a stopped executor;
2. raises `RuntimeError("Executor is busy")` if `is_available()` is false (for every shipped executor `is_available()` is just `running`, so this is the same condition as "not running" and is unreachable after step 1; there is no concurrency limit);
3. `await executor.execute_task(task)` (the whole execution, not just dispatch);
4. normalises with `_as_task_result`.

Exceptions raised by `schedule_task` propagate to `TaskManager`, which treats them as failures (retry policy, module 01).

### 4.4 Result and error normalisation

`_as_task_result` (`scheduler.py:179-196`):

| Executor returned | Result |
|---|---|
| a `TaskResult` | passed through unchanged (so `executor_id` stays unset for `DeviceExecutor` results: it fills `device_id` only) |
| a dict | `success = status.lower() in {"success","completed"}`; `output = data["output"]` else `data["result"]`; on failure `error = data["error"]` else `"Execution failed"`; `retryable = bool(data.get("retryable", True))`; `executor_id` and `device_id` filled in |
| anything else | treated as `{"output": value, "status": "success"}` |

Consequences, all deliberate: a failure with no `retryable` key is retryable by default; the stable error code for "no executor can run this" is the
string prefix `no_handler_for_capability:` in `error` ([builtin_and_server_executors.md](builtin_and_server_executors.md)); a device reply that
says `ok: false` is turned into a failed `TaskResult` inside `DeviceExecutor` before it gets here ([device_executor_protocol.md](device_executor_protocol.md)).

### 4.5 Control path (pause / resume / cancel)

`TaskManager.cancel/pause/resume` (`tasks/manager.py:1346/1414/1447`) call `ExecutorManager.cancel_task/pause_task/resume_task`, which look the
executor up by id and call the executor method.

- `supports_control_ack = True` only on `DeviceExecutor`. For it a `True` return means "the device sent `control_ack` with a status that is not `failure`/`none`".
- For in-process executors `TaskManager._cancel_on_executor` (`tasks/manager.py:1400`) treats "the awaiting coroutine really unwound within `cancel_ack_timeout`" as the acknowledgement.
- `pause` after dispatch fails with HTTP 409 `control_not_acknowledged` unless the executor acknowledges (`tasks/manager.py:1414-1445`); only `BuiltinExecutor` (cooperative `PauseGate`) and an acknowledging device can say yes. `ServerExecutor` cannot pause.

Details per executor: [device_executor_protocol.md](device_executor_protocol.md) section 4.4 and [builtin_and_server_executors.md](builtin_and_server_executors.md).

### 4.6 Observability

Every layer opens a span: `executor_manager.*`, `executor_scheduler.schedule_task` (with `executor_id`), `executor.device.execute_task`,
`executor.server.execute_task`, `executor.builtin.execute_task`. Parameters and results go through `mask_parameters`/`mask_result`
(`observability/sensitive.py`). The trace shows `executor_id` on the scheduler span.

## 5. Status with evidence

| Area | Status | Evidence |
|---|---|---|
| Registry, lifecycle, dispatch, normalisation | Implemented; core path exercised by the integration rig | `tests/integration/test_task_controls.py`, `tests/executors`, `tests/orchestration/test_builtin_executor_retry.py` all passed: `.venv/bin/python -m pytest tests/channels tests/transfer tests/task_events tests/server/test_terminal_api.py device/tests/test_terminal.py device/tests/test_transfer.py tests/executors tests/orchestration/test_builtin_executor_retry.py tests/integration/test_task_controls.py -q -p no:cacheprovider` -> **469 passed** (2026-12-11) |
| `ExecutorManager` itself | No dedicated unit test (registry, 5 s init timeout, duplicate register, `stop_all` failure isolation); only exercised through the rig | grep of `tests/` |
| `_as_task_result` | No direct test of the dict normalisation (status words, `retryable` default) | grep of `tests/` |

## 6. Claims in CLAUDE.md checked against the code

| CLAUDE.md says | Verdict |
|---|---|
| `ExecutorManager` with `DeviceExecutor`, `ServerExecutor`, `BuiltinExecutor` | Confirmed (`scheduler.py:71-73`, `app_context.py:296-297`) |
| "`ServerExecutor` - Backend-only tasks (`llm_reason`, search). Anything else FAILS (`no_handler_for_capability`)" | Half confirmed: anything else fails with that code (`server.py:242-251`, tested), but `llm_reason` and `search` never run through the normal path (see [builtin_and_server_executors.md](builtin_and_server_executors.md) section 4.2, ISS finding below) |
| "`DeviceExecutor` - WebSocket invoke/result frames" | Confirmed (`device.py:283-397`; result routed by `api/routes/devices.py:626-631`) |
| "`BuiltinExecutor` - system capabilities (chat.reply, task CRUD, schedules)" | Confirmed: runs whatever the `BuiltinCapabilityRegistry` holds (`builtin.py:90-150`) |
| "Where a plugin runs (`CapabilityRouter._executor_for`) ... Only built-in plugins (`builtin=True`) are served by the backend itself" | Confirmed for `_executor_for` (`capability_router.py:904-945`: builtin -> `server_executor`, `packageUrl` -> `device_executor`). Note that `server_executor` cannot run a plugin capability (it has no handler), so a `builtin=True` plugin whose capabilities are not also in the built-in registry would fail `no_handler_for_capability` (needs verification against the `agent` plugin wiring: its capabilities are registered through the built-in registry, which routes to `builtin_executor`) |

## 7. Known Limitations

1. The unused `ExecutorScheduler` queue (`queue_task` / `run_queued_tasks` / `save_state`, with a busy-spinning loop) was deleted (ISS-0231). The `stop()` TODO (wait for in-flight tasks) is still open; persisting queued tasks is not needed, because `TaskManager` persists tasks itself.
2. `ExecutorConfig`: `max_concurrent_tasks` and `allow_parallel_execution` now set the per-device cap on one-shot calls (`DeviceExecutor.max_in_flight_per_device`, applied by `ExecutorScheduler._apply_executor_limits`; ISS-0240). The rest of it (`host`, `port`, `executors` URLs, `allow_remote_execution`, `allow_local_execution`, `working_directory`) is still stored by `ExecutorManager` and read nowhere. `orchestration.max_concurrent_tasks` still says "No effect. Use executor.max_concurrent_tasks".
3. `ExecutorManager.deliver_result` is not called by anything (`devices.py:630,645` call the `device_executor` directly).
4. `BaseExecutor.invoke` is abstract, so every executor has to implement a method nothing in the task path calls (`DeviceExecutor.invoke` is dead; `ServerExecutor.invoke` sends a frame type `"task"` the device does not know; `BuiltinExecutor.invoke` raises). See ISS-0020.
5. `executors/__init__.py` does not export `DeviceExecutor` or `BuiltinExecutor`; `base.py` and `scheduler.py` carry stale comments ("BUG FIX", "Here you would typically ...").
6. `DeviceExecutor` results do not carry `executor_id` (see 4.4).

## 8. Tests

`tests/executors/` (2 files: server no-handler, device timing split), `tests/orchestration/test_builtin_executor_retry.py` (retryable flag per exception type),
`tests/orchestration/test_executor_for.py` and `test_builtin_routing.py` (router side), `tests/integration/test_task_controls.py` and `test_device_dag_flow.py` (the whole path with a fake device).

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-12 | 1.1 | Removed the unused scheduler queue | ISS-0231 |
| 2026-12-12 | 1.2 | `executor.max_concurrent_tasks` / `allow_parallel_execution` cap one-shot calls per device | ISS-0240 |

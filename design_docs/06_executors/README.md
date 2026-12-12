# 06 Executors

| Field | Value |
|---|---|
| Document ID | PAI-EXE-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read: all of `src/pai/executors/`, the call sites in `tasks/manager.py`, `app_context.py`, `capability_router.py`, `api/routes/devices.py`, and the Dart control handler; `.venv/bin/python -m pytest tests/channels tests/transfer tests/task_events tests/server/test_terminal_api.py device/tests/test_terminal.py device/tests/test_transfer.py tests/executors tests/orchestration/test_builtin_executor_retry.py tests/integration/test_task_controls.py -q -p no:cacheprovider`: 469 passed, shared with module 04) |

## Responsibilities

Runs a task on the executor the router chose: keeps the registry and lifecycle of executors (`ExecutorManager`), dispatches one task and normalises the
result (`ExecutorScheduler.schedule_task`), sends capabilities to devices and correlates their replies (`DeviceExecutor`), runs built-in capabilities
in-process with cooperative pause (`BuiltinExecutor`), and refuses everything else honestly (`ServerExecutor`). Also the cancel / pause / resume path
from `TaskManager` to the executor or device.

It does **not** choose the executor or device ([01 Orchestration](../01_orchestration/capability_routing.md)), decide retries or deadlines
(`TaskManager`, module 01), authorize or ask for confirmation ([08 Security](../08_security/README.md)), define the plugin format
([02 Plugin system](../02_plugin_system/README.md)), or implement the device side of the frames ([03 Device management](../03_device_management/remote_execution.md)).

## Packages

| Package | Role |
|---|---|
| `src/pai/executors/` | `base.py` (`BaseExecutor`), `manager.py` (`ExecutorManager`), `scheduler.py` (`ExecutorScheduler`), `device.py`, `server.py`, `builtin.py`, `models.py` (unused result models) |
| `src/pai/config/models/executor.py` | `ExecutorConfig` (stored, never read) |
| `device/src/pai_device/sandbox/` | Listed by the skeleton as part of this module; it is never imported and no executor uses it (ISS-0020, [03 device agent package](../03_device_management/device_agent_package.md)) |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [executor_architecture.md](executor_architecture.md) | PAI-EXE-001 | Registry, lifecycle, dispatch, result normalisation, control path, CLAUDE.md check | Approved (as built) | Partially Implemented (core Verified; queue API and `ExecutorConfig` unused) |
| [device_executor_protocol.md](device_executor_protocol.md) | PAI-EXE-002 | invoke/result/control frames, failure classification, ack timeouts, peer mismatches | Approved (as built) | Partially Implemented (backend side tested; peers do not ack) |
| [builtin_and_server_executors.md](builtin_and_server_executors.md) | PAI-EXE-003 | In-process executor, pause gate, `no_handler_for_capability`, unreachable server handlers | Approved (as built) | Implemented (`BuiltinExecutor`); Partially Implemented (`ServerExecutor`) |

## Related ADRs

None yet. Candidates: delete or finish `ServerExecutor`'s `llm_reason`/`search` handlers and the scheduler's queue API; define the control-frame key names once (`operation`/`status`) for every peer.

## Gaps and issues found (2026-12-11)

To be registered in [ISSUES.md](../ISSUES.md) by the index owner. ISS-0017/0018/0020/0023 already cover the Python agent's missing control ack, ignored idempotency key, dead `invoke` code and stale docstring.

| Type | Severity | Finding | Where |
|---|---|---|---|
| bug | Medium | `ServerExecutor` dispatches on `task.type` (a `TaskType`), so `llm_reason`/`search` never run; every task, including `llm_reason`, fails `no_handler_for_capability` (reproduced). `_search` is also a stub. CLAUDE.md describes the intent | [builtin_and_server_executors.md](builtin_and_server_executors.md) |
| bug | Medium | The Dart app's control handler reads `op` and acks with `op`/`ok`, the backend sends and matches `operation`/`status`: Android/desktop-app cancel and pause are never acknowledged (extends ISS-0017, which says Android was not audited) | [device_executor_protocol.md](device_executor_protocol.md) |
| debt | Low | Fixed (ISS-0231): the unused `ExecutorScheduler` queue (`queue_task/run_queued_tasks/save_state`) was deleted | [executor_architecture.md](executor_architecture.md) |
| debt | Low | `ExecutorConfig` read only for `max_concurrent_tasks` / `allow_parallel_execution` (the per-device cap, ISS-0240); `ExecutorManager.deliver_result`, `executors/models.py` result models unused; `DeviceExecutor` results lack `executor_id` | [executor_architecture.md](executor_architecture.md) |
| gap | Low | A deadline timeout does not send a `control` cancel to the device (needs verification); results are not bound to the device the invoke went to | [device_executor_protocol.md](device_executor_protocol.md) |
| gap | Low | `BuiltinExecutor` logs handler `params` at INFO unmasked (needs verification of retention) | [builtin_and_server_executors.md](builtin_and_server_executors.md) |
| gap | Low | No unit tests for `ExecutorManager`, `_as_task_result`, `plugin_failure`, `PauseGate` | per document |

## What was NOT audited

`device/src/pai_device/sandbox/` (dead, see module 03), the Android native (Kotlin) handling of `control` frames, the `agent` built-in plugin's registration path against `_executor_for` (whether any `builtin=True` plugin capability can reach `server_executor` in production), `TaskManager` retry/recovery internals (module 01), and live behaviour against a real device (no live run).

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Module audited; documents PAI-EXE-001 to PAI-EXE-003 written |

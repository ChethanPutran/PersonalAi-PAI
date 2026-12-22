# Builtin and Server Executors

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-EXE-003 |
| Title | BuiltinExecutor and ServerExecutor: in-process execution, pause gate, no-handler failure |
| Module | [06 Executors](README.md) |
| Status | Approved (as built) for `BuiltinExecutor`; `ServerExecutor` is a Proposed-and-abandoned design that survives only as the no-handler guard |
| Implementation status | `BuiltinExecutor` Implemented (retry flag tested; pause gate has no direct test); `ServerExecutor` Partially Implemented (guard Verified, `llm_reason`/`search` handlers unreachable) |
| Owner | Executors |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [executor_architecture.md](executor_architecture.md), [01 Orchestration: capability routing](../01_orchestration/capability_routing.md), [device_executor_protocol.md](device_executor_protocol.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/executors/builtin.py`, `src/pai/executors/server.py`, `src/pai/orchestration/builtin_capabilities.py`, `src/pai/orchestration/capability_router.py` (`_executor_for`, line 904) |

## 2. Problem Statement

Some capabilities run in the backend process (`chat.reply`, `task.*`, `schedule.*`, `notes.*`, `web.search*`, ...): they must go through the same
authorization, confirmation, audit, retry and pause machinery as device capabilities, without a device. A second executor exists for "server" plugins.

## 3. Goals and Non-Goals

### Goals
- Run a registered built-in handler in-process with the user id and task object; classify its failures as retryable or not.
- Cooperative pause for long built-ins that opt in.
- Never report success for something the server did not run.

### Non-Goals
- Defining built-in capabilities (`pai/orchestration/builtin_capabilities.py`, module 01; families in module 02/`BuiltinPlugin`).
- Security of the handler's output (guarded by the family, e.g. `ask_about_untrusted`).

## 4. Current Implementation

### 4.1 `BuiltinExecutor` (`executors/builtin.py`, name `builtin_executor`)

- `execute_task(task)` (`builtin.py:62-87` region): opens span `executor.builtin.execute_task`, runs `_execute_task`, logs a tool call with the masked result or the error.
- `_execute_task` returns a **status dict**, not a `TaskResult` (normalised by `ExecutorScheduler._as_task_result`):

| Situation | Result |
|---|---|
| no `capability`/`type` | `{"status":"failed","error":"task has no capability"}` (retryable by default) |
| capability not in the `BuiltinCapabilityRegistry` | failed, error lists the known ids, `retryable: False` (`builtin.py:114`) |
| handler returns | `{"status":"success","capability":..,"output": <handler result>}` |
| handler raises | `{"status":"failed","error":"<ExcType>: <msg>","retryable": not isinstance(exc,(ValueError,TypeError,KeyError,PermissionError))}` (`builtin.py:150-157`) |

- The handler is called `cap.handler(params, user_id=..., task=...)`; `pause=<PauseGate>` is added only if the handler declares a `pause` parameter or `**kwargs` (`_accepts_pause`, `builtin.py:18`).
- `PauseGate` (`builtin.py:26-48`) is an `asyncio.Event`; a handler calls `await pause.checkpoint()` between units of work. `pause_task`/`resume_task` flip the gate of the in-flight task id and return True, or False if the task is not in `_gates`. A capability that never calls `checkpoint()` must not declare `controls.pause` or the API would claim a pause that does nothing (stated in the class docstring; nothing enforces it).
- `cancel_task` returns False and does nothing: `TaskManager` cancels the awaiting coroutine, which interrupts the handler at its next `await`, and counts that as the acknowledgement (`tasks/manager.py:1400-1412`). A handler stuck in blocking, non-awaiting code cannot be cancelled.
- `invoke()` raises `NotImplementedError` by design (routing bug detector).
- The handler's parameters are logged at INFO (`"BuiltinExecutor: {} task={} user={} params={}"`, `builtin.py:~133`). Parameters of sensitive capabilities are masked in traces (`mask_parameters`) but not in this log line (see issues).

### 4.2 `ServerExecutor` (`executors/server.py`, name `server_executor`)

Routed to by `CapabilityRouter._executor_for` for plugins with `builtin=True` (`capability_router.py:904-945`; the cross-product at `capability_router.py:576-596` makes one target per online device).

- `execute_task(task)` accepts a dict or a model, reads `task_type = task["type"]` and `capability = task["capability"] or task_type` (`server.py:109-112`).
- Fails (never success) when not running, or when `type` is empty.
- Dispatch table `{"llm_reason": _llm_reason, "search": _search}` keyed on **`task_type`** (`server.py:141-146`). Anything else goes to `_generic_task`, which returns `{"status":"failed","error":"no_handler_for_capability: the server cannot run '<capability>'","retryable":False}` and logs a warning (`server.py:242-251`). Tested by `tests/executors/test_server_executor.py` (unknown capability and a device plugin both fail, `retryable` is False).
- `_llm_reason` calls `llm_service.complete(prompt, model, temperature, max_tokens)` (defaults 0.7 / 1000); `_search` validates `query` and then FAILS with a non-retryable `NonRetryableTaskError` that points at the `web_search` plugin (it used to return `{"query", "results": []}` as a success, which read as "searched, found nothing"; ISS-0230). Neither raises for a missing service until called.

**Finding (verified by running it, 2026-12-11).** `Task.type` is a `TaskType` (`one_shot`, `long_running`, `stream`; `tasks/models.py:379`, `common/enums/task.py`),
declared by the capability, never `llm_reason`. The dispatch key is therefore never `llm_reason` or `search` for a task coming from `TaskManager`:
`ServerExecutor.execute_task(Task(capability="llm_reason", parameters={"prompt": "hi"}))` returned `no_handler_for_capability: the server cannot run 'llm_reason'`
(and the `task_type` in the dict is the enum). The only way the two handlers run is a direct call with a dict whose `type` is `llm_reason`/`search`, which no code in `src/` does.
CLAUDE.md's description ("Backend-only tasks (`llm_reason`, `search`)") describes the handlers' intent, not the behaviour. In practice `ServerExecutor` is only the guard that
makes a mis-routed capability fail loudly. The model-backed server capabilities that do work (`text.summarize`, `document.*`, `image.describe`, ...) are built-ins and run on `BuiltinExecutor`.

`planning/llm_tasks.py:9` and `causal/analyzer.py:35` still list `llm_reason` as a known LLM-task prefix, and `goal_decomposer.py:1324` picks `llm_reason` as a fallback capability name; no registered capability is named that (not verified for plugin manifests; grep of `plugin_registry` found none in the orchestration code path I read).

### 4.3 Failure matrix (how errors reach `TaskManager`)

| Origin | `TaskResult.retryable` | Why |
|---|---|---|
| Built-in `ValueError/TypeError/KeyError/PermissionError` | False | bad input / denial is final |
| Built-in other exception | True | may be transient |
| Built-in unknown capability | False | will still be missing |
| ServerExecutor no handler | False | will still have no handler |
| ServerExecutor handler raises `NonRetryableTaskError/ValueError/TypeError/KeyError/PermissionError` (missing prompt or query, no LLM service, no search backend) | False | the same call can never work (ISS-0230) |
| ServerExecutor handler raises anything else (provider timeout, dropped connection) | True | may be transient |
| `SchedulerError` for a missing executor id or an unknown executor | False | wiring error (ISS-0230); "Executor is not running" stays True, "Executor is busy" (a `RuntimeError`) stays True |
| Dict failure with no `retryable` key | True (`scheduler.py:193`) | default |

## 5. Status with evidence

- Retry classification: `tests/orchestration/test_builtin_executor_retry.py` (4 cases, passed in the 469-test run, see [executor_architecture.md](executor_architecture.md)).
- No-handler guard: `tests/executors/test_server_executor.py` (2 cases, passed).
- Pause gate: exercised only through `tests/integration/test_task_controls.py` (a pausable capability pauses with an ack); `PauseGate` has no unit test.
- `llm_reason` / `search` handlers: no test, unreachable (above). Status: Partially Implemented.

## 6. Known Limitations

1. `llm_reason`/`search` handlers unreachable; `_search` reports that no backend is wired instead of faking an empty success (ISS-0230); `ServerExecutor.invoke` sends a `"task"` frame type that does not exist in `DeviceMessageType` (dead).
2. `_as_task_result` gives built-in and server failures `retryable=True` unless the executor says otherwise, so a failing built-in that raises e.g. `RuntimeError` is retried with backoff up to the task retry budget; side-effecting built-ins (e.g. `artifact.create`, `transfer.send`) should be checked for idempotency by their owners (module 01 attempt/idempotency design, [PAI-ORCH-008](../01_orchestration/execution_engine/execution_records_and_provenance.md)).
3. `BuiltinExecutor` logs `params` at INFO unmasked (`builtin.py` "BuiltinExecutor: {} task={} user={} params={}"): for capabilities that take sensitive parameters (document text, note bodies) this writes them to the application log. Needs verification of what the log sink retains.
4. A built-in cannot be cancelled while blocked in synchronous code.

## 7. Tests

`tests/executors/test_server_executor.py`, `tests/orchestration/test_builtin_executor_retry.py`, `tests/orchestration/test_builtin_routing.py`, `test_builtin_quality.py`, `test_builtin_plugins.py`, `test_executor_for.py`.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-12 | 1.1 | ServerExecutor failures carry `retryable` (deterministic = False); `_search` fails instead of faking success; `SchedulerError.retryable` | ISS-0230 |
| 2026-12-22 | 1.2 | `ServerExecutor.execute_task` dispatches on the capability id (the task type stays a fallback); test `tests/executors/test_server_executor.py::test_dispatch_follows_the_capability_not_the_task_type` | ISS-0109 |

# Device Executor Protocol

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-EXE-002 |
| Title | DeviceExecutor: invoke / result / control frames and failure handling |
| Module | [06 Executors](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (backend side Implemented and tested with a fake device; the Python agent never acknowledges control frames and the Dart app reads the wrong key, section 6) |
| Owner | Executors |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [executor_architecture.md](executor_architecture.md), [03 remote execution](../03_device_management/remote_execution.md) (the device-agent side: this document does not repeat it), [websocket_architecture.md](../04_communication/websocket_architecture.md), [message_protocol.md](../04_communication/message_protocol.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/executors/device.py`, `src/pai/devices/models.py` (`DeviceMessage`, `DeviceFrame`), `src/pai/common/enums/device.py`, `src/pai/api/routes/devices.py:604-680` (`dispatch_device_frame`), `src/pai/observability/frames.py`, `frontend/lib/device/device_connection_service.dart` |

## 2. Problem Statement

A capability that lives on a device is run by sending a frame over the device's single WebSocket and waiting for the matching reply. The executor
must correlate replies, turn device-side failures into honest `TaskResult`s, give up at a deadline, and support cancel/pause with a truthful
"did the device acknowledge" answer.

## 3. Goals and Non-Goals

### Goals
- Correlate `invoke` to `result` by `request_id`; one future per request.
- Never report success for a reply that says failure (including a plugin's `{"ok": false}` nested in the agent's envelope).
- Cancel stops the backend wait immediately and reports whether the device confirmed.

### Non-Goals
- The device agent's handling of these frames ([03 remote execution](../03_device_management/remote_execution.md)).
- Authorization / remote-access switches (they are checked before the task reaches the executor, in `SecurityManager.authorize`).

## 4. Current Implementation

### 4.1 Frames (backend -> device)

`DeviceMessage` (`devices/models.py:15-32`), sent by `DeviceManager.send`, which dumps it to JSON (`devices/manager.py:933-945`):

| Field | Meaning |
|---|---|
| `type` | `invoke` or `control` (`DeviceMessageType`) |
| `request_id` | fresh `uuid4` per execution attempt (`device.py:315`); the correlation key |
| `task_id` | the task id (used by cancel/pause lookups) |
| `capability`, `parameters` | what to run |
| `idempotency_key` | `task.idempotency_key or task.id`; "a device that already ran this key must not run it again" (nothing on the Python agent honours it: ISS-0018) |
| `attempt` | `retry_count + recovery_count` |
| `source_device_id` | the device the request came from (`authorization.source_device_id`, else `metadata`); the device refuses remote invokes when its switch is off |
| `operation` (control only) | `pause` / `resume` / `cancel` |
| `status` (control only) | `running` |

### 4.2 Frames (device -> backend)

`DeviceFrame` (`devices/models.py:35-55`, `extra="allow"`) is parsed once in the WebSocket loop; unknown keys are kept in `model_extra`. Routed by
`dispatch_device_frame` (`api/routes/devices.py:604-680`):

| `type` | Handler |
|---|---|
| `result` | `device_executor.deliver_result(request_id, frame)` |
| `control_ack` | `device_executor.handle_control_ack(frame)`; unmatched -> debug log only |
| `stream.start`, `stream.frame` | `TaskManager.on_stream_frame(frame)` (publishes `task.stream`) |
| `stream.end` | `on_stream_frame`, then `deliver_result` (an open-ended stream task completes here) |

`DeviceFrame.failed` is `bool(error) or success is False` (`models.py:53-55`).

### 4.3 `execute_task` (`device.py:283-397`)

1. Refuses with a `TaskResult(error=...)` if the executor is not running or the task has no `device_id`.
2. Creates `request_id`, registers `_pending[request_id]` (future) and `_in_flight[task_id] = (request_id, device_id)`, binds the request to the trace (`frame_trace.bind`).
3. `device_manager.note_activity(device_id)` then `send`.
4. Waits on the future with `get_task_timeout(task)` (`tasks/models.py:244`: `task.timeout` for one-shot; `inf` for `long_running`/`stream`, translated to "no deadline", `device.py:332-334`).
5. Classifies the reply:

| Reply | `TaskResult` |
|---|---|
| `frame.failed` | `success=False`, `error = frame.error or "Device reported failure"`, `output = frame.result` |
| `plugin_failure(frame.result)` (top-level `ok:false`, or the agent envelope `{"ok":true,"data":{"ok":false,...}}`, `device.py:52-66`) | `success=False`, `error = message or error`, `output` = the plugin's dict; `retryable` set by `device_result_retryable` (the plugin's own flag, else `False` for the `NON_RETRYABLE_DEVICE_ERRORS` set at `device.py:41-49`, else unset = retry) |
| anything else | `success=True`, `output = frame.result` |
| no reply in time | `error = "Device <id> did not respond in <t>s"`, retryable (default) |
| send raised (device offline) | `error = str(exc)` |

6. `finally`: pops `_pending` and `_in_flight`, closes frame tracing, records the masked result on the span. The span also carries `device_timing`
(`round_trip_ms`, `device_handle_ms`, `network_and_queue_ms`, `device_plugin_run_ms`, from `device_timing()`, tested in `tests/executors/test_device_timing.py`).

### 4.4 Control (cancel / pause / resume)

- `cancel_task(task_id)` (`device.py:131-169`): pops `_in_flight`; **cancels the local future at once** (the backend stops waiting even if the device ignores the frame); sends `control` with `operation=cancel`; waits `cancel_ack_timeout = 3.0 s` (`device.py:109`) for `control_ack`. Returns True iff an ack arrived whose `status` is not `failure`/`none`. `False` means "abandoned": the device may still complete the action.
- `pause_task` / `resume_task` (`_send_control`, `device.py:171-213`): need an `_in_flight` entry; wait `control_ack_timeout = 5.0 s`; same truthiness. Without an ack `TaskManager` answers 409 `control_not_acknowledged` and leaves the task running (`tasks/manager.py:1414-1445`).
- The ack is matched on `(request_id, operation)` (`handle_control_ack`, `device.py:215-221`); a frame without `operation` can never match.
- Tested end to end with a fake device in `tests/integration/test_task_controls.py` (acked pause, unacknowledged pause leaves the task running, cancel outcome recorded).
- The timeout path: when the executor's own wait times out, `DeviceExecutor` calls `cancel_task` (a `control` cancel, ack wait up to `cancel_ack_timeout`) before it reports the failure; when the `TaskManager` deadline passes first, `_run_pausable` runs `_cancel_on_executor` through its `on_timeout` hook. Both are best effort (a failing or unacknowledged cancel never hides the timeout), so a retry may still meet a device that ignored the frame (ISS-0115, ISS-0139; ISS-0018 is the device-side dedupe).

### 4.5 Shutdown

`shutdown()` cancels every pending future and clears `_pending`; `_pending_acks` and `_in_flight` are not cleared (they are emptied by their own `finally` blocks).

## 5. Status with evidence

Backend side Implemented. Evidence: the 469-test run listed in [executor_architecture.md](executor_architecture.md) section 5 (`tests/integration/test_task_controls.py`, `test_device_dag_flow.py`, `tests/executors/test_device_timing.py`). Status is "Partially Implemented" for the protocol as a whole because the peers do not implement the control half:

## 6. Known Limitations and Findings

1. **Python agent**: no `control` handler and no `control_ack` sender (ISS-0017, documented in module 03); the 3 s cancel ack always times out and the plugin keeps running.
2. **Dart app (Android/Linux desktop) uses different key names than the backend** (new finding): the backend sends the operation in `operation` (`DeviceMessage.operation`, dumped by `model_dump`), but `_handleControl` reads `message['op']` (`frontend/lib/device/device_connection_service.dart:546-548`, and `DeviceFrame.controlOp` reads `raw['op']`, `frontend/lib/protocol/device_enums.dart:126`). `op` is therefore always null and the handler returns without acknowledging ("missing request_id or unknown op"). If it did acknowledge, it sends `op` and `ok` (`device_connection_service.dart:581-588`), while the backend matches on `operation` and decides on `status` (`device.py:160-161,215-221`). The backend's own enum docstring also says `op` (`common/enums/device.py` `DeviceControlOp`). Net effect: cancel/pause of an Android task is never acknowledged. Not run end to end (no device); read from both sides.
3. `idempotency_key` / `attempt` are ignored by the agent (ISS-0018).
4. `deliver_result` binds a result to a `request_id` but not to the device the invoke was sent to: any connected device of any user that knows a pending `request_id` could resolve it. The id is an unguessable `uuid4` and only appears in frames to the target device, so this is defence in depth only (Low, needs verification that no other path discloses request ids).
5. After a timeout or cancel a late `result` frame is dropped with a debug log; nothing records that the action may have run.
6. `ServerExecutor.invoke`, `DeviceExecutor.invoke` are dead code (ISS-0020).

7a. **Disconnect.** A dropped device keeps its in-flight tasks for `disconnect_grace_seconds` (30 s: a socket often returns within seconds, and a result that arrives after the reconnect still resolves the task). If it is still not connected afterwards the tasks fail with a retryable `DeviceDisconnectedError`; before ISS-0227 they waited for their timeout, or forever when they had none. The failure says the action may or may not have run.

7b. **Per-device cap.** `DeviceExecutor.max_in_flight_per_device` (from `executor.max_concurrent_tasks`, 0 = no limit; `allow_parallel_execution: false` = 1) is how many ONE-SHOT calls one device may hold at once. More wait for a slot, first come first served (an `asyncio.Semaphore` per device); a call cancelled while waiting gives nothing back to leak. Streams and long-running tasks are not counted: they hold a device for as long as they run and would starve everything else. The `TaskManager` deadline includes the wait, so a call that waits too long times out like any other (ISS-0240).

## 7. Tests

`tests/executors/test_device_timing.py`, `tests/integration/test_task_controls.py`, `tests/integration/test_device_dag_flow.py`, `tests/integration/test_retry_idempotency_recovery.py` (rig with a scripted device, `tests/integration/rig.py`). Gaps: no unit test for `plugin_failure` nesting or `NON_RETRYABLE_DEVICE_ERRORS` (only through the rig), none for a result arriving after cancel, none for the Dart key names.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-12 | 1.1 | A timed-out task now sends the device a cancel (executor wait and manager deadline) | ISS-0115, ISS-0139 |
| 2026-12-12 | 1.2 | In-flight tasks fail after a grace period when their device disconnects (`DeviceManager.on_disconnect`, `DeviceExecutor.disconnect_grace_seconds`) | ISS-0227 |
| 2026-12-12 | 1.3 | Per-device cap on one-shot calls | ISS-0240 |

## Late results: a device that answers after the backend gave up (ISS-0252)

- **Before:** a result sent while the socket was down was lost on the device (`ws.send` raised, nothing kept), and a result arriving after the backend stopped waiting (timeout, disconnect grace over) was dropped (`deliver_result` found no pending future). The task stayed FAILED with `may_have_run`, although the action had happened.
- **Device:** `pai_device/outbox.py` (`ResultOutbox`, `<state_dir>/outbox/<request_id>.json`, 0600, at most 50 files of 256 KiB, 24 h) keeps the frame when `DeviceAgent._send_result` cannot send it; after every (re)connect `_flush_outbox` resends them marked `late: true` and removes a file only after its send succeeded.
- **Executor:** `DeviceExecutor` remembers the requests it gave up on (`_abandoned`, bounded 500, request id -> task id + device). A `result` for one of them from THAT device goes to `late_result_handler` (bound lazily to `TaskManager.accept_late_result` in the device WS route); from another device it is ignored.
- **Task:** `TaskManager.accept_late_result` changes only a task that is FAILED with `metadata.may_have_run` (set by `_handle_failure`) and only on SUCCESS: FAILED -> COMPLETED, `metadata.reconciled_late_result`, attempt status `completed_late`, events `task.completed` + `task.reconciled`. Cancelled, retrying, completed or unknown-outcome-free tasks are never touched; a late failure only records an attempt.
- **Acknowledgement (ISS-0255):** the backend answers EVERY `result` frame with `{"type": "result_ack", "request_id"}` (taken, a repeat, or too late). The device now keeps each result in the outbox from the moment it is sent and deletes it only on `result_ack`; after every reconnect `_flush_outbox` resends whatever is unacknowledged, marked `late`. So a result lost on a dying connection (accepted by the socket, never read by the server) is also recovered. A repeat is harmless: no pending request and nothing abandoned means it is ignored and acknowledged again. Against a backend that never acknowledges, files stay until the 24 h limit and are resent on each reconnect (bounded at 50).
- **Telling the user (ISS-0255):** when a late success reconciles a task, `TaskManager.on_reconciled` (wired in `app_context.py`) appends an assistant message to its chat session (`orchestration/late_result_notice.py`): the step did run, and which steps that depended on it never ran (transitive, not completed, from the plan row; chat steps excluded). Nothing is restarted: `POST /plans/{id}/resume` accepts only `interrupted` plans, and its prior outputs come from `completed` attempts (a `completed_late` one does not count), so a one-tap resume needs a separate change. The user asks again.
- **Not done:** no rollback (device actions cannot be undone), no postcondition re-check for a late result, no automatic or one-tap restart of the skipped dependents.
- Tests: `tests/executors/test_late_result.py`, `tests/orchestration/test_late_result_notice.py`, `device/tests/test_result_outbox.py`.


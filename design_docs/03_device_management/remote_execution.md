# Remote Execution

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-003 |
| Title | Running a capability on a device: invoke/result protocol |
| Module | [03 Device management](README.md) |
| Status | Approved (as built), with gaps listed in section 5 |
| Implementation status | Partially Implemented (invoke/result done and the switch re-check Verified by running; cancel/pause acknowledgement and idempotent replay are not implemented in the Python device agent: both Verified missing; sequential dispatch and no device-side timeout added by the deep audit) |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [device_architecture.md](device_architecture.md), [remote_access_switches.md](remote_access_switches.md), [capability_routing.md](../01_orchestration/capability_routing.md), [device_agent_package.md](device_agent_package.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/executors/device.py` (`DeviceExecutor.execute_task`, `deliver_result`, `cancel_task`, `handle_control_ack`), `DeviceManager.send`, `dispatch_device_frame` in `src/pai/api/routes/devices.py`, `DeviceAgent._handle_task` / `_handle_ws_message` in `device/src/pai_device/agent/agent.py`, `DevicePluginManager.invoke` in `device/src/pai_device/plugins.py` |

## 2. Problem Statement

The planner chooses a capability and the router chooses a device (possibly not the one the user typed on). The backend then
has to make that device run the capability, wait for the answer, and be able to stop waiting, without trusting the device
blindly and without letting a device run work it was not asked for.

## 3. Goals and Non-Goals

### Goals
- One request/response protocol over the existing WebSocket, correlated by `request_id`.
- The device re-checks the owner's remote-use switch itself.
- Failures (timeout, device error, plugin-level `ok:false`) become a failed `TaskResult`, never a hang.

### Non-Goals
- Choosing the device and plugin: [capability routing](../01_orchestration/capability_routing.md).
- Authorization, confirmation, audit: security module (they run before the frame is sent).
- Plugin install/uninstall frames: plugin system module (the switch rule is in [remote_access_switches.md](remote_access_switches.md)).

## 4. Current Implementation

### 4.1 Backend: `DeviceExecutor.execute_task`

1. Needs `task.device_id` (else "Task has no device_id").
2. Builds `DeviceMessage(type="invoke", request_id=<uuid4>, task_id, capability, parameters, idempotency_key=task.idempotency_key or task.id, attempt=retry_count+recovery_count, source_device_id=<trusted, from task.authorization>)` and registers a future in `_pending[request_id]` and `_in_flight[task_id]`.
3. `note_activity(device_id)` (idle timer), then `DeviceManager.send` (traced as a tool call, `last_seen` refreshed on success). Not connected: `RuntimeError("Device ... is not connected")` becomes a failed result.
4. Waits for the future with `get_task_timeout(task)`; infinite timeout means no deadline (streaming / long-running).
5. The WebSocket route calls `deliver_result(request_id, frame)` for `result` frames and for `stream.end`; `stream.start/frame` go to `TaskManager.on_stream_frame`.
6. Result mapping: frame `error` or `success:false` is a failure; else `plugin_failure(frame.result)` (`{"ok": false, ...}` from the plugin) is a failure with an optional `retryable` flag; else success with `frame.result` as output. Timeout: "Device X did not respond in Ns". Device-side `device_timing` (handle_ms, run_ms) is added to the trace.

### 4.2 Device: `DeviceAgent._handle_ws_message` / `_handle_task`

- Only `invoke` (or the legacy `task` envelope) with both `request_id` and `capability` runs anything. Task, plan, schedule, agent, transfer-progress and managed-server events broadcast to every device are explicitly ignored, so an event can never be mistaken for an instruction.
- Remote-use gate: `_is_remote(source_device_id)` is true when the field is empty or differs from this device's id. If remote and `remote_access["invoke"]` is false the agent answers a `result` with `success:false` and "Remote plugin use is turned off on this device." The state starts closed and only follows `connected` / `device.remote_access` frames.
- Built-in agent capabilities (`BuiltinCapabilities`) are handled first; then per-plugin folder settings (`_enforce_plugin_config`, `PathPolicy`); then `DevicePluginManager.invoke` (Python or native adapter, serialized per adapter by a lock).
- Reply: `{"type":"result","request_id","result":{"ok":true,"data":...}|{"ok":false,"error":...},"device_timing":{...}}`.

### 4.3 Other server-to-device frames handled by the agent

`transfer.upload|download`, `watch.set`, `terminal.*`, `channel.*`, `plugin.install|uninstall|config`, `device.remote_access`, `device.switches`, `device.presence`, `ping`. Their designs belong to the transfer, watch, terminal and plugin documents; they share this socket and the same gates (owner switches pushed in the `connected` frame).

### 4.4 Interactive/remote use cases

`POST /devices/{id}/invoke` (plugin tester) is not a shortcut: it builds an `ExecutionContext` (`origin=USER_DIRECT`, `source_device_id` from `X-PAI-Device-Id`) and a `TaskSpec` and calls `TaskManager.run`, so authorization, confirmation and audit are unchanged. Only a server-decided admin skips the confirmation prompt (never policy denies), and only below HIGH risk: a HIGH/CRITICAL action (static registry or manifest `risk`) or one whose approval is pinned to exact parameters (`consent.binding.BOUND_PARAMETERS`: `shell.exec`, `process.kill`, `docker.start|stop|restart`, `transfer.*`) waits for approval like anyone's (HTTP 202, `awaiting_confirmation`). The route marks the skip `ExecutionContext.admin_pre_approval`; `TaskManager.run` drops it once the capability is resolved (`security/risk/pre_approval.admin_pre_approval_covers`). The app's local tester preflight (`POST /authorize/preflight`) applies the same rule (ISS-0438: a stolen admin token must not run host commands unasked). Needs the device owned by the caller and connected (409 otherwise).

`POST /system/actions/execute` (admin only) runs an action AS another user through `execute_action`: nothing is pre-approved (that user's grants and confirmations apply) and every call is audited as `action_execute` (admin, user, capability, device).

## 5. Known Limitations (confirmed in source)

- **(Fixed 2026-12-12, ISS-0017) Control frames were not handled by the Python agent.** The agent now answers them (section 5.1 below). Original finding:  `DeviceExecutor.cancel_task/pause_task/resume_task` send a `control` frame and wait `cancel_ack_timeout` (3 s) for a `control_ack`. `device/src/pai_device` has no handler for `control` and never sends `control_ack` (grep): the frame falls to the "Unhandled WS message" warning and the backend gives up locally after 3 s while the plugin keeps running. The Android/Flutter agent was not audited here.
- **(Fixed 2026-12-12 for the key, ISS-0018; `attempt` is still unread) Idempotency key and attempt were ignored on the device** (grep `idempotency_key` in `device/src`: no hit), although `DeviceMessage` says "a device that already ran this key must not run it again". A recovery re-send can run a capability twice on a Python device.
- `DeviceExecutor.invoke()` (the simple helper) sends no `source_device_id`, so a device treats it as remote. Nothing in `src/` calls it (grep).
- The `DeviceExecutor` class docstring says it serves plugins with `runtime.kind == "native"`; since CLAUDE.md and `CapabilityRouter._executor_for` route every plugin with a downloadable artifact here, the docstring is stale.
- Timeout means "no reply", not "did not run": the device may still complete the work.
- An invoke to a device whose WebSocket dropped mid-flight is only detected by timeout, not by the disconnect (`_pending` futures are not failed on detach).

## 6. Implementation Tasks / Acceptance (for follow-up)

- Agent: answer `control` with `control_ack` and cancel the running adapter call, or declare `supports_control_ack` false per device.
- Agent: keep a bounded set of recent `idempotency_key`s and return the stored result for a repeat.
- Fail pending futures of a device in `detach_connection`.
- Fix the `DeviceExecutor` docstring.

## 7. Implementation Status and Verification

Partially Implemented. Device-side gate: `device/tests/test_device_remote_access.py` and `test_transport_plugins.py` pass in the 489-test device run (2026-12-11, 1 skipped, unrelated). Backend `DeviceExecutor` behaviour is covered by executor tests under module 06 and was not re-run here. No test sends a `control` frame to the Python agent.

### 5.1 Device-side supervision (2026-12-12, ISS-0017, ISS-0018, ISS-0256)

- **One task per invoke.** `DeviceAgent._start_invoke` runs each `invoke` as an `asyncio` task keyed by `request_id` (at most `MAX_CONCURRENT_INVOKES` = 8 at once), so the receive loop keeps reading `ping`, `control`, terminal, channel, watch and transfer frames while a plugin runs. The same `request_id` twice runs once.
- **Cancel.** `control` with `operation: cancel` (the old `op` spelling is accepted) cancels that task and waits up to 2 s for it to unwind, then sends `control_ack {operation, status}`: `success` stopped, `unknown` nothing of that request runs here (already finished: the backend counts it as acknowledged), `failure` did not stop in time, `none` for `pause`/`resume` (not supported). A cancelled invoke sends no result frame and nothing goes to the outbox.
- **Time limit.** The invoke frame carries `timeout_seconds` (`get_task_timeout`; absent for long-running and stream tasks). The device stops the plugin at that limit and answers `{ok: false, code: "device_timeout"}`. The backend still times out on its own and sends a cancel, which then acks `unknown`.
- **Duplicate keys.** `pai_device.invoke_guard.InvokeDedup` (in memory, 128 entries, 10 min, 256 KiB per result): a key that is running is joined (the second request gets the same result; cancelling the joiner leaves the first run alone), a recent success is replayed (`deduplicated: true` on the result frame), a failure, timeout or cancel is forgotten so a retry runs again.
- **Synchronous `invoke`** (the documented reference interface; every shipped plugin is async) runs in a worker thread (`asyncio.to_thread`), so it no longer blocks the loop. A cancel or time limit abandons its result: a thread cannot be killed, so the work may finish unseen. Coroutine plugins are awaited as before.
- **Reconnect report (ISS-0257).** After every `connected` frame the agent sends `device.tasks {running, unsent}` (request ids of its running invokes and of finished results still in the outbox). `DeviceExecutor.note_connected` stamps when the connection was accepted, and `reconcile_device` fails every request still awaited that was sent BEFORE that stamp and is in neither list (the device restarted and lost it, or never got it): the same "may or may not have run" error as a disconnect, so non-idempotent actions are not retried blindly. A request sent after the stamp is never failed (the report was built before the device saw it). Work the device runs for a request the backend abandoned is NOT cancelled: the late-result path (ISS-0252) wants its outcome.
- **Heartbeat lease (ISS-0258).** Every WS heartbeat also carries `tasks {running, unsent}`. `reconcile_device(..., min_age=15 s)` fails a request that is older than that and in neither list: a connected device that went silent on a running task is found within one heartbeat (default 20 s), with no per-task timer, also for long-running tasks. Fencing was reviewed and not added: `request_id` + device id, `StaleTaskWrite` (ISS-0229) and the device-side key dedup already keep a stale device from committing.
- **Not covered:** subprocesses a plugin started are not killed with it; Android was not audited (Dart handler fixed, ISS-0108); a socket drop does not cancel running work.

### 5.2 Turning remote use off stops what is running (2026-12-13, ISS-0266, part of ISS-0015)

`DeviceManager.set_remote_access(invoke=False)` calls the hooks registered with `on_remote_invoke_revoked`. `DeviceExecutor` registers one: every
in-flight task on that device whose source device is not the device itself (web, schedule, agent or another device) has its waiting call failed
with a plain, non-retryable reason ("Remote plugin use was turned off on this device while the task was running, so it was stopped.") and
the device gets a `control` cancel frame (no ack awaited; the caller is already answered). The device agent does the same on its side when a
`device.remote_access` frame turns `invoke` off (`_cancel_remote_invokes`: remote runs are cancelled, its own keep running, no result frame),
so it holds even if the backend's frame is lost. Disabling a plugin or revoking one permission is covered in 5.3. Not covered: turning the INSTALL switch off during an install (an install is a tracked operation with its own watchdog). Tests:
`tests/executors/test_remote_use_revoked.py`, `device/tests/test_invoke_supervision.py`.

### 5.3 Disabling a plugin or revoking a permission stops what is running (2026-12-13, ISS-0273, part of ISS-0015)

`PluginManager` tells `DeviceManager.plugin_access_revoked(user_id, plugin_id, device_id, capabilities)` (`None` = any) when: a user disables a plugin (`disable`: that user's tasks of the plugin, on every device), a plugin is disabled on one device (`set_device_enabled(False)`: every user's tasks of it there), or a device reports a permission that was `granted` and no longer is (`report_device_permissions`: only the capabilities whose manifest `permissions` include it). `DeviceExecutor` records `(user, plugin, capability)` per in-flight task and stops the matching ones exactly as in 5.2 (waiting call failed with a plain non-retryable reason, `control` cancel frame to the device); tasks of other plugins, users or devices are untouched. Limits: the permission signal is the device's own report (the device re-checks before every invoke, so it also refuses new calls itself); a report is trusted only for a permission that was already `granted`; an enable or a grant stops nothing; a task not yet sent to a device is not affected (the normal gate refuses it when it runs). Tests: `tests/executors/test_plugin_revoked_during_run.py`.

## Deep audit 2026-12-11

Full evidence in [device_agent_deep_audit.md](device_agent_deep_audit.md) (PAI-DEV-010), section 4.1. Ran a fake backend frame stream against the real `DeviceAgent`:

- ISS-0017 CONFIRMED: a `control` frame is logged as `Unhandled WS message`; no `control_ack`, nothing cancelled.
- ISS-0018 CONFIRMED: the same `request_id` + `idempotency_key` sent twice (attempt 1, 2) ran the plugin twice. No key cache, `attempt` unread.
- The remote-use switch is re-checked on the device (missing `source_device_id` counts as remote; fail closed until the backend reports the switch). The "device re-checks permissions before every invoke" claim holds only for the owner's FOLDER settings: reported permission states are not known to the Python agent.
- New: frames are handled one at a time, so a slow invoke delays `ping/pong`, terminal, channel, watch and transfer frames (2.0 s measured); there is no device-side invoke timeout; a plugin with a synchronous `invoke` stops the event loop (1.5 s measured).
- Frame validation: a non-hashable `capability` or non-dict `parameters` ends as an `ok:false` result (safe), with no schema check.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-12 | 1.1 | Device-side supervision: cancellable invoke tasks, `control_ack`, time limit, idempotency-key dedup (section 5.1) | ISS-0017, ISS-0018, ISS-0256 |
| 2026-12-13 | 1.2 | Synchronous plugin `invoke` runs in a worker thread | ISS-0256 |
| 2026-12-13 | 1.3 | Reconnect report `device.tasks` and `reconcile_device` | ISS-0257 |
| 2026-12-13 | 1.4 | Heartbeat lease (`tasks` in the heartbeat, `min_age` reconcile) | ISS-0258 |
| 2026-12-13 | 1.5 | Turning remote use off cancels running remote tasks, backend and device (section 5.2) | ISS-0266 |
| 2026-12-13 | 1.6 | Disabling a plugin or revoking a permission cancels the running tasks it covers (section 5.3) | ISS-0273 |
| 2026-12-23 | 1.7 | The admin tester skip no longer covers HIGH/CRITICAL or parameter-bound actions; admin execute-as-user is audited (section 4.4) | ISS-0438 |

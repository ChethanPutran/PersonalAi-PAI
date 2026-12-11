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

`POST /devices/{id}/invoke` (plugin tester) is not a shortcut: it builds an `ExecutionContext` (`origin=USER_DIRECT`, `source_device_id` from `X-PAI-Device-Id`) and a `TaskSpec` and calls `TaskManager.run`, so authorization, confirmation and audit are unchanged. Only a server-decided admin skips the confirmation prompt (never policy denies). Needs the device owned by the caller and connected (409 otherwise).

## 5. Known Limitations (confirmed in source)

- **Control frames are not handled by the Python agent.** `DeviceExecutor.cancel_task/pause_task/resume_task` send a `control` frame and wait `cancel_ack_timeout` (3 s) for a `control_ack`. `device/src/pai_device` has no handler for `control` and never sends `control_ack` (grep): the frame falls to the "Unhandled WS message" warning and the backend gives up locally after 3 s while the plugin keeps running. The Android/Flutter agent was not audited here.
- **Idempotency key and attempt are ignored on the device** (grep `idempotency_key` in `device/src`: no hit), although `DeviceMessage` says "a device that already ran this key must not run it again". A recovery re-send can run a capability twice on a Python device.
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

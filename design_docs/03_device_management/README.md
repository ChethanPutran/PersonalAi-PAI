# 03 Device management

| Field | Value |
|---|---|
| Document ID | PAI-DEV-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `tests/devices tests/managed_servers tests/security/test_device_enrollment.py`: 109 passed; `device/tests`: 489 passed, 1 skipped; `tests/plugins/test_remote_access.py tests/server/test_account_and_remote_access_api.py tests/update`: 26 passed) |

## Responsibilities

Keeps the durable and live record of the user's devices; registers them and keeps their identity stable; carries the one
WebSocket per device over which work is sent and results come back; gives the owner per-device switches for anything done
to a device from outside it; issues device-scoped credentials (enrollment); runs the optional managed cloud server; updates
the agent; collects crash reports; and ships the separate `pai-device` agent package.

It does **not** decide which device runs a task ([01 Orchestration](../01_orchestration/capability_routing.md)), authorize
actions (security), define the plugin format (plugin system), or implement the terminal, watch, transfer and channel
features that ride the same socket (their own documents).

## Packages

| Package | Role |
|---|---|
| `src/pai/devices/` | `DeviceManager`, `DeviceRegistry`, `DeviceInfo` and frame models, `WebSocketDeviceConnection`, enrollment, crash report store (`connection.py` and `capabilities.py` are unused, see issues) |
| `src/pai/managed_servers/` | `ManagedServerService`, `ServerProvider` (Docker, remote provisioner), `pai-provisioner` |
| `src/pai/updates/` | `UpdateService` (backend updater, manifest relay), `PluginRegistryInstaller` |
| `src/pai/security/tokens/device_scope.py`, `src/pai/security/remote_access.py` | Device token and path allow-list; the remote-access rule (read here only for the device-facing rules) |
| `src/pai/api/routes/devices.py`, `servers.py`, `updates.py` | REST and the device WebSocket |
| `device/src/pai_device/` | The device agent (separate package `pai-device`; imports nothing from `pai`: verified by grep) |
| `device/src/pai_update/` | Shared signed-update engine (shipped inside `pai-device`, imported by the backend too) |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [device_architecture.md](device_architecture.md) | PAI-DEV-001 | Device model, registry, connection lifecycle, presence, REST surface | Approved (as built) | Implemented (thin tests) |
| [device_registration.md](device_registration.md) | PAI-DEV-002 | Registration, identity reuse, ownership, rename, delete | Approved (as built) | Implemented |
| [remote_execution.md](remote_execution.md) | PAI-DEV-003 | invoke/result protocol, device-side gate, plugin tester | Approved (as built) | Partially Implemented (no control ack, no idempotent replay on the Python agent) |
| [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md) | PAI-DEV-004 | Single-use enrollment, device-scoped JWT, route allow-list | Approved (as built) | Verified |
| [remote_access_switches.md](remote_access_switches.md) | PAI-DEV-005 | `allow_remote_install/invoke`, log streaming, terminal switches | Approved (as built) | Verified (server enforcement call sites located, security audits them) |
| [device_agent_package.md](device_agent_package.md) | PAI-DEV-006 | `pai-device` layout, isolation rule, runtime loops, config | Approved (as built) | Implemented (`sandbox/` is dead code) |
| [managed_cloud_server.md](managed_cloud_server.md) | PAI-DEV-007 | Per-user container server, provisioner, quotas | Approved (as built), off by default | Verified with fakes (no real Docker run) |
| [device_updates.md](device_updates.md) | PAI-DEV-008 | Signed updates, relay, plugin auto-update | Approved (as built) | Implemented |
| [presence_history.md](presence_history.md) | PAI-DEV-020 | Online/offline history per device, admin detail view | Approved (as built) | Implemented |
| [resource_reporting.md](resource_reporting.md) | PAI-DEV-021 | CPU/memory/GPU/network/battery figures devices report, owner switch, 10-day history | Approved (as built) | Implemented (Android Kotlin not built) |
| [crash_reports.md](crash_reports.md) | PAI-DEV-009 | Redacted crash reports | Approved (as built) | Implemented (redaction Verified weak) |
| [device_agent_deep_audit.md](device_agent_deep_audit.md) | PAI-DEV-010 | Deep audit 2026-12-11: invoke path, install, update trust, terminal, transfer, watch, crash | Audit record | Verified by running (findings open) |

Deep audit 2026-12-11: terminal gates, transfer path rules, watch spec validation (ISS-0077 confirmed), path policy, the update trust model
and the invoke path were run against hostile input: see [device_agent_deep_audit.md](device_agent_deep_audit.md). The log channels
(`channels/`) and the document indexer (`indexer/`) were read only for their policy hooks.

Terminal, watchers, transfers and live log channels (`device/src/pai_device/terminal.py`, `watch/`, `transfer/`, `channels/`, `indexer/`)
were not audited in the first pass; they are covered by their own tests (`device/tests/test_terminal.py`, `test_watch.py`,
`test_transfer.py`, `test_channels.py`, `test_indexer.py`, all passing) and, when written, by documents in modules 04 and 11.

## Related ADRs

None for this module yet. Candidates: whether to keep or delete `device/src/pai_device/sandbox/`; whether device tokens
should be revocable before expiry.

## Gaps and issues found (2026-12-11)

Detailed in the feature documents; to be registered in [ISSUES.md](../ISSUES.md) by the index owner.

| Type | Severity | Finding | Where |
|---|---|---|---|
| gap | medium | Python agent never handles `control` frames or sends `control_ack`; cancel/pause of a device task is unacknowledged | [remote_execution.md](remote_execution.md) |
| gap | medium | `idempotency_key` and `attempt` are sent but ignored by the agent: a recovery re-send can run a capability twice | [remote_execution.md](remote_execution.md) |
| mismatch | low | `GET /updates/manifest` is not on the device-token allow-list, so the relay is unusable by managed containers (silent GitHub fallback) | [device_updates.md](device_updates.md) |
| debt | low | Dead code: `devices/connection.py`, `devices/capabilities.py`, `DeviceConfig` fields, `DeviceExecutor.invoke`, `pai_device/sandbox/` | [device_architecture.md](device_architecture.md), [device_agent_package.md](device_agent_package.md) |
| mismatch | low | Ownership errors inconsistent (403 vs 404) on `disconnect`, `DELETE`, `invoke`, leaking that an id exists | [device_registration.md](device_registration.md) |
| bug | low | Registry-miss reload drops the four `allow_*` switches (fail-closed) | [device_architecture.md](device_architecture.md) |
| doc | low | `device/README.md`, `managed_servers/README.md`, `device_websocket` docstring and `DeviceExecutor` docstring are stale | per document |
| gap | low | No test enforces the "`pai_device` imports nothing from `pai`" rule; no tests for registry, presence expiry, WS dispatch, terminal-switch audit | [device_agent_package.md](device_agent_package.md) |

CLAUDE.md versus code: CLAUDE.md lists a `sandbox` part of the agent (none is in use) and says the agent has `transport (HTTP/WS client)`
etc. (true); it does not mention that `pai-device` also ships `pai_update` or that the backend imports `pai_device` for the embedded agent.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Module audited; documents PAI-DEV-001 to PAI-DEV-009 written |

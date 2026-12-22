# Managed Cloud Server

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-007 |
| Title | One PAI-run container per user running `pai-device` |
| Module | [03 Device management](README.md) |
| Status | Approved (as built); feature is off by default |
| Implementation status | Verified at unit and API level with fakes; a real Docker/provisioner run was not done in this audit |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-22 |
| Version | 1.1 |
| Related Documents | [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md), [remote_access_switches.md](remote_access_switches.md), [device_agent_package.md](device_agent_package.md); operator guide `docs/user_guides/cloud-infa-integration.md`; `src/pai/managed_servers/README.md` |
| Related ADRs | none yet |
| Implementation References | `src/pai/managed_servers/service.py` (`ManagedServerService`, `ServerSwitches`, `normalize_agent_settings`), `provider.py` (`ServerProvider`, `ContainerSpec`, `UnconfiguredProvider`), `docker_provider.py`, `remote_provider.py`, `provisioner.py`, `src/pai/api/routes/servers.py`, `src/pai/config/models/managed_servers.py`, table `ManagedServerModel`, `docker/Dockerfile.provisioner`, `docker/managed-servers-egress.sh` |

## 2. Problem Statement

A user without a strong machine wants heavy tasks to run in the cloud. PAI runs a container per user with the device agent,
which appears as an ordinary `server` device, without ever putting the owner's password in it and without giving the backend
the Docker socket.

## 3. Goals and Non-Goals

### Goals
- Lifecycle: create, start, stop, destroy, update, idle auto-stop, restart reconciliation.
- One server per user (database `UNIQUE(user_id)`; 409 `server_limit_reached`).
- Credentials by enrollment only; stop keeps the volume, destroy removes it.
- Operator-set limits: size presets, monthly hours quota, sandbox runtime requirement, egress script.

### Non-Goals
- Multi-server per user, other providers (E2B/Daytona) beyond the `ServerProvider` seam, billing.

## 4. Current Implementation

### 4.1 State machine

Statuses: creating, starting, running, stopping, stopped, destroying, failed (constants in `service.py`). Heavy steps run as background tasks (`_spawn`, one per server, cancelled by the next operation); every change is saved, published (`managed_server.updated`) and pushed to the owner's devices as `managed_server.update` frames. `GET /servers/me` is for first load.

- **create**: validates name (1..80), preset, idle timeout (5..`max_idle_timeout_minutes`); inserts the row (container `pai-srv-<16 hex>`, volume `...-data`); background `_provision`: `_ensure_device` (register the device record first with the pre-chosen id, set it OFFLINE, apply the four switches once) then `_launch`.
- **_launch**: refuses if `require_sandbox_runtime` and no verified runtime (`sandbox_unavailable`); mints an enrollment secret; `provider.start(ContainerSpec)` with env `PAI_BACKEND_URL`, `PAI_ENROLL_TOKEN`, `PAI_DEVICE_TYPE=server`, `PAI_DEVICE_NAME` and the owner's `PAI_LOG_LEVEL` (only agent setting allowed); then `_await_online`.
- **ready** = `DeviceManager.is_connected` (WebSocket up), polled each `poll_seconds`; enrollments are then revoked. Container exit while waiting: `container_exited`; no connection in `start_timeout_seconds` (180): `start_timeout`.
- **stop**: removes the container, keeps the volume; start later mints a fresh secret. **destroy**: removes container and volume, unregisters the device, revokes secrets, deletes the row; `DELETE /devices/{id}` on its device calls this.
- **idle** (`sweep`, every `check_interval_seconds`): stop when no invocation was sent for `idle_timeout_minutes` (hook `DeviceManager.note_activity`) and nothing is busy (open terminal, active watch or transfer via the `busy` callback; a failing check counts as not idle). Quota exceeded stops regardless of busy (`status_reason: quota`).
- **reconcile** at startup: starting rows with a running container resume waiting, otherwise fail with "PAI restarted..."; running rows whose container is gone become stopped (`lost`); stopping/destroying resume; stopped/failed rows with a leftover container are stopped. A provider error never blocks backend startup.

### 4.2 Provider seam and provisioner

`ServerProvider` protocol: `start/stop/destroy/state/logs/sandbox`. Implementations: `DockerProvider` (backend runs the `docker` CLI; development), `RemoteProvider` (HTTP to `pai-provisioner` with `PAI_PROVISIONER_TOKEN`; production, config default `provider: remote`), `UnconfiguredProvider` (feature on, no secret: every action fails with a message, state raises so reconcile cannot rewrite records). The provisioner holds the Docker socket and enforces image, limits, `pai-srv-` names and volumes, four allowed env keys, labels and network itself.

### 4.3 Controls

Hardening per container: `--cap-drop ALL`, no-new-privileges, CPU/memory/pids caps, no published ports; optional gVisor `runtime`, `enforce_disk_quota`; host script `docker/managed-servers-egress.sh` for egress. Quota: `default_monthly_hours_limit` (null unlimited) with per-account admin override; `start` answers 403 `compute_quota_exceeded`. Owner-set: name, size preset (from the admin's), idle timeout, four switches (defaults install and invoke on, terminal and log streaming off), log level.

### 4.4 API (`/servers`, login token only; a device credential is refused by middleware)

Owner: `GET /options`, `GET /me`, `POST` (202), `PATCH /me`, `POST /me/start|stop` (202), `DELETE /me` (202), `GET /me/logs`. Admin: `GET /admin/all`, `POST /admin/{id}/stop`, `PUT /admin/{id}/hours-limit`, `DELETE /admin/{id}`. All audited as `MANAGED_SERVER_CHANGED`. Errors are `{"detail": {"code", "message"}}`; 503 `managed_servers_disabled` when off.

## 5. Known Limitations

- `src/pai/managed_servers/README.md` says "`docker_provider.py` is the only implementation"; `remote_provider.py` exists and is the default. Its API list also omits the admin `stop` and `hours-limit` routes (described later in the same file).
- Plain Docker is not a boundary for hostile code; `runtime: runsc` and `require_sandbox_runtime` are opt-in.
- The provisioner has root-equivalent power on the host; its port must stay on an internal network (operator duty).
- Disk quota only on filesystems that support `--storage-opt size=`.
- Containers are enrolled with a 7-day device token that nobody refreshes while the container is stopped; a start mints a new enrollment secret, so this is fine, but a running container offline for over 7 days cannot re-sign in until restarted.
- Egress filtering is outside the codebase's runtime (host script).
- Not exercised here: a real Docker daemon, the provisioner container, gVisor, and the egress script against iptables (the egress test checks the script text/commands only; see `tests/managed_servers/test_egress_script.py`).
- `backend_url` and `provisioner_url` follow `PAI_PORT` / `PAI_PROVISIONER_PORT` (`src/pai/config/ports.py`) unless set (ISS-0404, fixed 2026-12-22). `docker/docker-compose.yml` still needs `backend_url: http://pai-api:<PAI_PORT>`, because its servers use a private network.
- A host firewall that drops container-to-host traffic (ufw's default) blocks a server from reaching the published port; the operator must allow it (`sudo ufw allow in on docker0 to any port <PAI_PORT> proto tcp`).

## 6. Implementation Tasks / Acceptance (for follow-up)

- Fix the module README statement about providers.
- A smoke test against a real provisioner in CI (optional job).

## 7. Implementation Status and Verification

Verified (unit/API with fakes). `.venv/bin/python -m pytest tests/devices tests/managed_servers tests/security/test_device_enrollment.py -q -p no:cacheprovider`: 109 passed, 16 warnings, 2026-12-11 (about 70 test functions are in `tests/managed_servers`: service, API, docker provider, provisioner, egress script). One warning to note: `RuntimeWarning: coroutine 'Lifecycle._do_emit' was never awaited` (`src/pai/core/lifecycle.py:133`) shows in the managed server and enrollment tests.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-22 | 1.1 | Default URLs take their port from the environment | A changed `PAI_PORT` left cloud servers on port 8000 (ISS-0404) |

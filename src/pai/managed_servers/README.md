# Managed cloud server

One PAI-run container per user, running `pai-device` (`docker/Dockerfile.device`), so a user without a strong machine
can run heavy tasks in the cloud. It shows up as an ordinary `server` device; plugins run on it through
`DeviceExecutor` like on any other device.

**Status:** complete (service, routes, provisioner, app and web UI, hardening). Operator and user guide: `docs/user_guides/cloud-infa-integration.md`.

## API (`src/pai/api/routes/servers.py`)
`GET /servers/options`, `GET /servers/me`, `POST /servers` (202), `PATCH /servers/me`, `POST /servers/me/start|stop` (202),
`DELETE /servers/me` (202), `GET /servers/me/logs`; admin: `GET /servers/admin/all`, `DELETE /servers/admin/{id}`.
Errors are `{"detail": {"code", "message"}}`. Progress is pushed as `managed_server.update` frames. A device credential
(the container's own token) is refused on all of it. `DELETE /devices/{id}` on the server's device removes the whole server.

## The provisioner (`provisioner.py`, `docker/Dockerfile.provisioner`, compose profile `cloud-servers`)
Only this container holds the Docker socket. The backend (`provider: remote`, `RemoteProvider`) asks it over HTTP with a shared
secret (`PAI_PROVISIONER_TOKEN`); the provisioner enforces the policy itself: one fixed image, capped CPU / memory / disk / pids,
names and volumes of the form `pai-srv-<16 hex>[-data]`, four allowed env keys, labels and network set by it. It never touches a
container whose name is not a `pai-srv-` one, and only removes a container's own volume. So a compromised backend cannot ask
for a privileged container, a host mount or another image. `provider: docker` (the backend runs the CLI itself) is for
development only.

Enable: `managed_servers: {enabled: true, provider: remote}` in config.yaml (`provisioner_url` follows `PAI_PROVISIONER_PORT`,
`backend_url` the published `PAI_PORT`; `docker/docker-compose.yml` needs `backend_url: http://pai-api:<PAI_PORT>`); `PAI_PROVISIONER_TOKEN` and `DOCKER_GID` in `.env`; `docker compose --profile cloud-servers up`.

## Pieces
- `service.py` `ManagedServerService`: create / start / stop / destroy / update, idle auto-stop, reconcile after a restart.
  Heavy steps run in background tasks; each change is saved (`managed_servers`), published (`managed_server.updated`)
  and pushed to the owner's devices as `{"type": "managed_server.update", "server": ...}`.
- `provider.py` `ServerProvider`: the seam. `docker_provider.py` (the `docker` CLI) and `remote_provider.py` (asks `pai-provisioner` over HTTP, the backend never holds the Docker socket) are the implementations.
- Config: `managed_servers:` (`config/models/managed_servers.py`), **off by default**. Size presets, image, backend URL
  as the container sees it, `runtime` (gVisor `runsc`), `network`, idle timeouts.

## Rules
- **One server per user**: `managed_servers.user_id` is UNIQUE (the database enforces it, the service answers 409
  `server_limit_reached`).
- **No password in the container**: it gets `PAI_ENROLL_TOKEN` (single use, 15 min) and trades it for a device token
  (see CLAUDE.md, "Device credentials"). The secret is revoked once the device connects. Secrets reach Docker through a
  0600 env file, never argv.
- **Ready = WebSocket connected** (`DeviceManager.is_connected`). `register()` alone marks a device online, so the
  pre-created device is set offline until the container really connects.
- **Switches live on the device record** (`allow_remote_install/invoke`, `allow_terminal`, `allow_log_streaming`),
  changed through the existing device routes. `create(switches=...)` only sets them once.
  Defaults: install and invoke on, terminal and log streaming off.
- **Stop keeps the volume**: stop removes the container; start runs a new one on the same volume with a fresh secret.
  Only destroy removes the volume (and the device and record).
- **Owner's choices vs the operator's**: the owner sets name, size (from the admin's presets), idle timeout, the four device switches and the agent's **log level** (`managed_servers.agent_settings`, passed as `PAI_LOG_LEVEL` at every start). Paths, timings and every other agent setting are the operator's: `normalize_agent_settings` refuses them (400 `invalid_setting`, 422 for an unknown field) and the provisioner's env allow-list + value rule refuses them again.
- **Idle** = no invocation sent to the device for `idle_timeout_minutes` (hook: `DeviceManager.note_activity`, called
  by `DeviceExecutor`), and nothing busy: no open terminal, active watch or active transfer.
- Hardening per container: `--cap-drop ALL`, `no-new-privileges`, CPU / memory / pids limits, no published ports, never
  the Docker socket. Plain Docker is not a boundary for hostile code: set `runtime: runsc` in production.

## Known limits
- Disk quota (`--storage-opt size=`) only with `enforce_disk_quota: true` on a filesystem that supports it.
- Egress is filtered only by the optional host script `docker/managed-servers-egress.sh` (see Hardening); `network` itself only selects a Docker network.
- The provisioner holds the Docker socket (root-equivalent on the host): keep it on the internal network, never publish its port.
- Removing a server's device from the device list removes the server and its files: the UI confirms it.

Tests: `.venv/bin/python -m pytest tests/managed_servers -q`.

## UI

- App: Profile -> Devices -> "Cloud server" (`frontend/lib/cloud_server/cloud_server.dart` controller, `frontend/lib/ui/profile/cloud_server_section.dart`). It listens to the `managed_server.update` frame.
- Web: the Settings page (`/account/settings`), `#cloud-server` panel. The cloud server's device cannot be removed from the device list; remove the server instead.
- Switches are chosen at creation and changed afterwards through the device's own routes (`/devices/{id}/remote-access|terminal-access|log-streaming`).

## Hardening (phase 5)

- **Sandbox runtime.** `runtime` (e.g. `runsc`, gVisor; set `PAI_PROVISIONER_RUNTIME` for the provisioner) is only trusted after the provider asks the Docker daemon whether it is installed (`ServerProvider.sandbox()`, `GET /v1/info` on the provisioner). `require_sandbox_runtime: true` makes every start fail with `sandbox_unavailable` unless it is. Startup logs which runtime is in use; the admin list (`GET /servers/admin/all`) reports `sandbox` and `sandbox_required`.
- **Egress policy.** `docker/managed-servers-egress.sh apply` (root, on the Docker host) lets servers reach the public internet and the backend port only: no container-to-container, no LAN / cloud-metadata / CGNAT ranges, no other host services. `print` shows the rules, `remove` deletes exactly them (tagged `pai-managed-servers`). Servers must reach the backend through the host gateway (`backend_url: http://host.docker.internal:<port>`), not through another Docker network.
- **Compute quota.** `default_monthly_hours_limit` (null = unlimited) caps the hours a server may RUN per calendar month (UTC). Run time is added to `managed_servers.usage_seconds` whenever a run ends (stop, idle, lost, failure), the run in progress is counted live, and a new month starts from zero. At the limit the idle sweep stops the server (`status_reason: quota`, even if busy) and `start` answers 403 `compute_quota_exceeded`. Every server view carries `usage: {used_hours, limit_hours, exceeded}`.
- **Admin.** `POST /servers/admin/{id}/stop` (reason `admin`), `PUT /servers/admin/{id}/hours-limit {hours|null}` (beats the default for that account), `DELETE /servers/admin/{id}`. All audited.
- Tests: `tests/managed_servers` (quota, sandbox, admin routes, `test_egress_script.py`).

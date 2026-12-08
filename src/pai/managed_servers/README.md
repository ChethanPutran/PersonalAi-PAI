# Managed cloud server

One PAI-run container per user, running `pai-device` (`docker/Dockerfile.device`), so a user without a strong machine
can run heavy tasks in the cloud. It shows up as an ordinary `server` device; plugins run on it through
`DeviceExecutor` like on any other device.

**Status: service layer only (phase 2).** There are no HTTP routes, UI or provisioner sidecar yet (phases 3 and 4).

## Pieces
- `service.py` `ManagedServerService`: create / start / stop / destroy / update, idle auto-stop, reconcile after a restart.
  Heavy steps run in background tasks; each change is saved (`managed_servers`), published (`managed_server.updated`)
  and pushed to the owner's devices as `{"type": "managed_server.update", "server": ...}`.
- `provider.py` `ServerProvider`: the seam. `docker_provider.py` is the only implementation (the `docker` CLI).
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
- **Idle** = no invocation sent to the device for `idle_timeout_minutes` (hook: `DeviceManager.note_activity`, called
  by `DeviceExecutor`), and nothing busy: no open terminal, active watch or active transfer.
- Hardening per container: `--cap-drop ALL`, `no-new-privileges`, CPU / memory / pids limits, no published ports, never
  the Docker socket. Plain Docker is not a boundary for hostile code: set `runtime: runsc` in production.

## Known limits
- Disk quota (`--storage-opt size=`) only with `enforce_disk_quota: true` on a filesystem that supports it.
- Egress is not filtered yet (`network` only selects a Docker network).
- The backend needs a Docker endpoint (`docker_host`); a restricted socket proxy / sidecar comes in phase 3.

Tests: `.venv/bin/python -m pytest tests/managed_servers -q`.

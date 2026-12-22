# Cloud server (PAI-managed device)

A user without a powerful machine can ask PAI for **one cloud server**: a Docker container, run by PAI on the same
host as the backend, that runs `pai-device`. It appears in the device list as an ordinary `server` device, so heavy
tasks (a long browser job, a build, a file conversion) run there instead of on a phone or laptop.

A user who already has a server installs `pai-device` on it themselves; that path is unchanged. This document is only
about the server **PAI creates for them**.

Off by default (`managed_servers.enabled: false`). Code: `src/pai/managed_servers/` (see its README for the module
level notes), UI in `frontend/lib/cloud_server/` and `src/pai/api/user/settings.html`.

## What the user gets

- **Create** it in the app (Profile -> Devices -> Cloud server) or on the web (Settings page). One per user; a second
  create answers 409 `server_limit_reached`.
- **Choices at creation:** a name, a size (`small` 1 CPU / 2 GB / 10 GB, `medium` 2 / 4 / 20, `large` 4 / 8 / 40 by
  default), the auto-stop time (5 minutes to `max_idle_timeout_minutes`), and four switches:

  | Switch | Default | Meaning |
  |---|---|---|
  | `allow_remote_install` | on | PAI may install, remove, enable and disable plugins on it from outside the device |
  | `allow_remote_invoke` | on | chat, schedules and agents may run plugin capabilities on it |
  | `allow_terminal` | off | the owner may open a live terminal on it |
  | `allow_log_streaming` | off | lines of files on it may leave it (live logs) |

  The switches live on the device record and are changed later through the usual device routes
  (`/devices/{id}/remote-access|terminal-access|log-streaming`); the create form only sets them once.
- **Start / stop / remove.** Stop removes the container and keeps the volume, so files and installed plugins survive.
  Start runs a new container on the same volume. Remove deletes the container, the volume (everything stored on the
  server), the device and the record. Removing the server's device from the device list does the same, so the UI asks
  to confirm; the web page hides "Remove device" for it.
- **Auto-stop.** The server stops by itself after `idle_timeout_minutes` without work. "Work" means a capability was sent
  to the device, or a terminal is open, a watch is active or a transfer is running. The volume is kept.
- **Monthly hours**, when an operator sets a limit: the page shows "Used X of Y h this month"; at the limit the server
  is stopped and cannot start until next month or until an admin raises it.
- **What runs inside.** Plugins and capabilities run there like on any device. Command-line tools that need an account
  of their own (a vendor chat CLI that signs in with a login) do not work in a managed container: it never receives
  the owner's credentials, by design. The user signs in to such a tool inside the server's terminal if they want it.

## How it fits together

```
 app / web ──HTTPS──▶ backend (pai-api)                      Docker host
                        │  ManagedServerService                ┌───────────────────────────┐
                        │  (state, quota, idle sweep)          │ pai-provisioner           │
                        │            │ HTTP + PAI_PROVISIONER_TOKEN   (only holder of the  │
                        │            └───────────────────────▶│  Docker socket; enforces  │
                        │                                      │  image, limits, names)    │
                        │                                      └────────────┬──────────────┘
                        │◀── WebSocket (device-scoped token) ──┐            │ docker run
                        │                                      │   ┌────────▼───────────────┐
                        └──────────────────────────────────────┴───│ pai-srv-<id>: pai-device│
                                                                   │ volume pai-srv-<id>-data│
                                                                   └─────────────────────────┘
```

1. The user creates a server. The backend inserts a `managed_servers` row (UNIQUE `user_id`), pre-creates the device
   record (offline) with the chosen switches, and starts a background task.
2. The backend mints a single-use **enrollment secret** (15 minutes, only its hash is stored) and asks the provisioner
   to run the container with `PAI_ENROLL_TOKEN`, the backend URL and the device name.
3. The container trades the secret at `POST /devices/enroll` for a **device-scoped token** (7 days, renewed through
   `POST /devices/token/refresh`), saves it in its state directory, registers and opens its WebSocket.
4. The server is `running` only when that WebSocket is connected (registering over HTTP alone is not enough). The
   enrollment secret is then revoked.
5. Every change is saved, published on the event bus (`managed_server.updated`) and pushed to the owner's connected
   devices as `{"type": "managed_server.update", "server": ...}`, so the UI never polls for progress.

States: `creating -> starting -> running -> stopping -> stopped -> starting ...`, plus `failed` and `destroying`. After a
backend restart the service reconciles the records with what Docker actually runs (a start interrupted by the restart
becomes `failed`; a running record whose container is gone becomes `stopped`, reason `lost`).

## Security model

| Concern | How it is handled |
|---|---|
| Owner's password in the container | Never. Only the single-use enrollment secret, which is exchanged for a device-scoped token. |
| What the container's token can do | Only device paths (register, heartbeat, plugin catalog / artifacts / reports, transfers, its own `/devices/{id}/...`). It cannot log in, chat, confirm tasks, change switches or open terminals; login-only routes and WebSockets refuse it, and it is refused on `/servers/*`. |
| Docker socket | Held only by `pai-provisioner`. The backend asks over HTTP with a shared secret. A compromised backend cannot request another image, a bigger limit, a host mount, a privileged container or touch a container that is not named `pai-srv-<16 hex>`. |
| The container itself | `--cap-drop ALL`, `no-new-privileges`, CPU / memory / pids limits, no published ports, secrets passed through a 0600 env file (not argv), volume only its own. |
| Isolation from the host kernel | Plain Docker shares it. Set a sandbox runtime (gVisor `runsc`) and `require_sandbox_runtime: true`: the provider verifies the runtime is really installed before a start. |
| Network | Optional host firewall rules (below). Without them a container can reach whatever its Docker network can. |
| Other users | Everything is per user: someone else's server is "not found", admins included for the user routes. |
| Cost | Per-user monthly hours limit; one server per user; size presets capped by the provisioner. |
| Audit | Create, update, start, stop, remove and every admin action are written to the audit log (`MANAGED_SERVER_CHANGED`). |

## Setting it up (operator)

1. **Build the images** from the repo root:
   ```bash
   docker build -f docker/Dockerfile.device -t pai-device .
   docker build -f docker/Dockerfile.provisioner -t pai-provisioner .
   ```
2. **`.env`:**
   ```
   PAI_PROVISIONER_TOKEN=<openssl rand -hex 32>      # at least 24 characters
   DOCKER_GID=<stat -c %g /var/run/docker.sock>
   PAI_PROVISIONER_RUNTIME=runsc                      # optional, recommended (gVisor)
   ```
3. **`config/config.yaml`:**
   ```yaml
   managed_servers:
     enabled: true
     provider: remote                       # the provisioner; `docker` = backend runs the CLI (development only)
     backend_url: http://pai-api:8000       # the backend as the CONTAINER sees it (docker-compose.yml; use your PAI_PORT)
     require_sandbox_runtime: true          # refuse to start servers without the sandbox
     default_monthly_hours_limit: 200       # optional; null = unlimited
   ```
   Validate with `.venv/bin/pai-validate-config`.
4. **Start:** `docker compose -f docker/docker-compose.yml --profile cloud-servers up -d`. The compose file creates the
   `pai-servers` network, attaches the backend to it, and runs the provisioner read-only, without capabilities, with no
   published port.
5. **Check:** `GET /servers/options` answers `enabled: true`; as admin, `GET /servers/admin/all` shows `sandbox`
   (the runtime in use, or `null`).

### Configuration reference (`managed_servers:`)

| Key | Default | Notes |
|---|---|---|
| `enabled` | `false` | master switch |
| `provider` | `remote` | `remote` or `docker` |
| `provisioner_url` | `http://provisioner:<PAI_PROVISIONER_PORT>` | secret is `PAI_PROVISIONER_TOKEN` in `.env` |
| `image` | `pai-device:latest` | the provisioner only runs the image it was configured with (`PAI_PROVISIONER_IMAGE`) |
| `backend_url` | `http://host.docker.internal:<PAI_PORT>` | the backend's address from inside the container; follows `PAI_PORT` in `.env` unless set |
| `network` | none | Docker network for the containers |
| `runtime` | none | sandbox runtime such as `runsc` |
| `require_sandbox_runtime` | `false` | start fails with `sandbox_unavailable` unless the runtime is installed and in use |
| `enforce_disk_quota` | `false` | `--storage-opt size=`; needs overlay2 on xfs with pquota |
| `presets` / `default_preset` | small, medium, large / `medium` | cpus, memory_mb, disk_gb, pids |
| `default_idle_timeout_minutes` / `max_idle_timeout_minutes` | `30` / `1440` | users choose within 5..max |
| `default_monthly_hours_limit` | none | hours a server may run per calendar month (UTC), at most 744 |
| `start_timeout_seconds` | `180` | how long a container may take to connect |
| `check_interval_seconds` | `60` | how often idle servers and quotas are checked |

The provisioner has its own ceilings (`PAI_PROVISIONER_MAX_CPUS`, `_MAX_MEMORY_MB`, `_MAX_DISK_GB`, `_MAX_PIDS`): a
preset above them is refused there even if the backend allows it.

## Operating it

### Sandbox runtime (gVisor)

Install `runsc` on the Docker host and register it as a Docker runtime, set `PAI_PROVISIONER_RUNTIME=runsc`, restart the
provisioner. The startup log says `containers run under the runsc sandbox`, or warns that it is not available. With
`require_sandbox_runtime: true` every start is refused until it is.

### Egress policy

`docker/managed-servers-egress.sh` (root, on the Docker host):

```bash
docker/managed-servers-egress.sh print                        # show the rules, change nothing
sudo docker/managed-servers-egress.sh apply  --network pai-servers --backend-port 8000
sudo docker/managed-servers-egress.sh remove --network pai-servers --backend-port 8000
```

It lets servers reach the public internet and the backend's port on the host, and drops container-to-container
traffic, private / link-local (including cloud metadata `169.254.169.254`) / CGNAT ranges, and every other service on the
host. Rules are tagged `pai-managed-servers`; `remove` deletes exactly those.

**It assumes the backend is reached through the host gateway** (`backend_url: http://host.docker.internal:<port>`
with the port published). The compose default reaches the backend over the `pai-servers` Docker network
(`http://pai-api:8000`), which sits inside a range the script drops, so do not apply the script with that layout as is.
Pick one: publish the backend port and use the host-gateway URL, or protect the network some other way.

### Compute quota

Run time is added to the server's monthly total whenever a run ends (stop, idle, lost, failure); the run in progress is
counted live; a new month starts from zero. At the limit the check loop stops the server even if it is busy
(`status_reason: quota`) and `start` answers 403 `compute_quota_exceeded`. An admin can set another limit for one account
(it beats the default) or clear it.

### Admin routes

| Route | Effect |
|---|---|
| `GET /servers/admin/all` | every user's server, plus `sandbox` and `sandbox_required` |
| `POST /servers/admin/{id}/stop` | stop one (`status_reason: admin`) |
| `PUT /servers/admin/{id}/hours-limit` `{"hours": 50}` | this account's monthly hours; `null` = back to the default |
| `DELETE /servers/admin/{id}` | remove it with its files |

### User routes

`GET /servers/options`, `GET /servers/me`, `POST /servers` (202), `PATCH /servers/me` (name, idle time),
`POST /servers/me/start|stop` (202), `DELETE /servers/me` (202), `GET /servers/me/logs?tail=`.
Errors are `{"detail": {"code", "message"}}`. Codes: `managed_servers_disabled`, `invalid_name`, `unknown_preset`,
`invalid_idle_timeout`, `server_limit_reached`, `server_busy`, `no_server`, `compute_quota_exceeded`,
`sandbox_unavailable`, `provider_error`; a failed start sets the record's `error` (for example `container_exited`,
`start_timeout`).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Create answers 503 `managed_servers_disabled` | `managed_servers.enabled` is false |
| Server goes `failed`: "provisioner is not reachable" / "PAI_PROVISIONER_TOKEN is not set" | the provisioner is not running (compose profile `cloud-servers`) or the token differs between `.env` of backend and provisioner |
| `failed`: "refused by the provisioner policy: image" | `managed_servers.image` differs from the provisioner's `PAI_PROVISIONER_IMAGE` |
| `failed`: `start_timeout` and the container is running | the container cannot reach `backend_url`. A host firewall such as ufw often blocks container -> host traffic: allow the Docker bridge to the backend port (`sudo ufw allow in on docker0 to any port <PAI_PORT> proto tcp`). Check `GET /servers/me/logs`. |
| `failed`: `container_exited` | read the logs; commonly a wrong `backend_url` or an expired / already used enrollment secret (just start again, a new one is minted) |
| `failed`: `sandbox_unavailable` | `require_sandbox_runtime` is on and `runsc` is not installed or `PAI_PROVISIONER_RUNTIME` is not set |
| Server stopped by itself | idle timeout (`status_reason: idle`), monthly hours (`quota`) or an admin (`admin`); files are kept |
| Provisioner cannot write its env file | the read-only container needs the `/tmp` tmpfs from the compose file |
| After a backend restart a server shows `stopped`, reason `lost` | its container disappeared (Docker restart, manual removal); start it again, the volume is intact |

## Known limits

- Docker on one host: no scheduling across hosts, and the host's CPU is shared by every server (limits are per container).
- Disk quota only where the filesystem supports `--storage-opt size=`.
- The provisioner holds the Docker socket (root-equivalent on the host): keep it on the internal network and never publish
  its port. A restricted socket proxy (`docker_host`) is supported.
- The egress script is host-level iptables and needs an operator; PAI does not apply it.
- One server per user, by design for now.

## Code map

| Area | Where |
|---|---|
| Service (lifecycle, idle, quota, reconcile) | `src/pai/managed_servers/service.py` |
| Provider seam, Docker and remote providers | `provider.py`, `docker_provider.py`, `remote_provider.py` |
| Provisioner sidecar and its policy | `provisioner.py`, `docker/Dockerfile.provisioner`, compose profile `cloud-servers` |
| Routes | `src/pai/api/routes/servers.py` |
| Device credentials and enrollment | `src/pai/security/tokens/device_scope.py`, `src/pai/devices/enrollment.py`, `device/src/pai_device/{transport,config}.py` |
| Config | `src/pai/config/models/managed_servers.py` |
| App UI | `frontend/lib/cloud_server/`, `frontend/lib/ui/profile/cloud_server_section.dart` |
| Web UI | `src/pai/api/user/settings.html` (`#cloud-server`) |
| Egress rules | `docker/managed-servers-egress.sh` |

## Tests

```bash
.venv/bin/python -m pytest tests/managed_servers tests/security/test_device_enrollment.py device/tests/test_device_credential_signin.py -q
cd frontend && flutter test test/cloud_server test/ui/cloud_server_section_test.dart
```

Not covered by automated tests: applying the egress rules and running under a real gVisor runtime (both need root on
a Docker host); verify them on the target machine after setup.

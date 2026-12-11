# Live Terminal

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-006 |
| Title | Live terminal: a shell on one of the owner's devices, relayed over WebSocket |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (server API and Python device pty, tests run 2026-12-11); Flutter and admin-page clients not run |
| Owner | Communication (security review by module 08) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | `src/pai/terminal/README.md`, [websocket_architecture.md](websocket_architecture.md), [03 remote access switches](../03_device_management/remote_access_switches.md), [channels_log_tail.md](channels_log_tail.md) (shares `TicketStore`) |
| Related ADRs | none yet |
| Implementation References | `src/pai/terminal/service.py`, `src/pai/api/routes/terminal.py`, `PUT /devices/{id}/terminal-access` in `src/pai/api/routes/devices.py:297`, `device/src/pai_device/terminal.py`, `frontend/lib/terminal/`, `src/pai/api/admin/static/terminal.html` + vendored xterm.js |

## 2. Problem Statement

The owner wants an interactive shell on a headless device (GPU server, managed container) from the app or admin panel, without SSH and without exposing anything an AI,
a schedule or another user could reach.

## 3. Goals and Non-Goals

### Goals
- A relay only: the backend stores nothing typed or printed.
- Several independent gates, each fail-closed; the device re-checks the switch itself.
- Sessions that cannot outlive their viewer, device, switch or time budget.

### Non-Goals
- Sandboxing the shell (it runs as the `pai-device` user on a real pty, on purpose), recording or replay, a capability for agents.

## 4. Current Implementation

### 4.1 Gates (`open_session`, `routes/terminal.py:52-78`) - in order

1. Caller owns the device; unknown or someone else's: 404 "Device not found" (admins included).
2. `allow_terminal` on the device is true (off by default), else 403 and an audit `TERMINAL_DENIED`.
3. Password throttle: 5 wrong passwords per user per 300 s locks with 429 (`TerminalService.password_*`, in memory, per process).
4. Account password re-entered for each session (`averify_password`), else 403 and a failure is counted; success clears the counter.
5. Device connected, else 409.
6. At most 3 open sessions per device (`MAX_SESSIONS_PER_DEVICE`, 409).

A device-scoped token cannot reach these routes (login-only).

### 4.2 Session flow

`POST /terminal/sessions` -> `{session_id, ticket, expires_in: 60}` (`trm_<16 hex>`; ticket from `TicketStore(ttl 60 s)`, stored hashed). The viewer opens `WS /terminal/{id}/stream?ticket=&cols=&rows=`; the route redeems the ticket (close 4401), `attach` marks it attached (one viewer only, 4409 otherwise) and sends `terminal.open` to the device with clamped size (cols 20-500, rows 5-200). Reconnect before the first attach: `POST /terminal/sessions/{id}/ticket`.

| Direction | Frames |
|---|---|
| viewer -> backend | `{"type":"input","data"}` (non-empty string, <= 16 KiB), `{"type":"resize","cols","rows"}`, `{"type":"close"}`, `{"type":"ping"}` -> `pong` |
| backend -> device | `terminal.open`, `terminal.input`, `terminal.resize`, `terminal.close` |
| device -> backend | `terminal.ready`, `terminal.output` (base64 text), `terminal.exit {code, reason}` |
| backend -> viewer | `ready`, `output`, `exit {code, reason}` |

Device frames are accepted only for the sending device's own sessions (`on_device_frame` checks `s.device_id == device_id`). The viewer-bound queue holds 256 frames; if it fills the session is ended ("the viewer could not keep up") rather than buffering without bound; the `exit` frame always gets in (older frames are dropped to make room).

### 4.3 Ending

`end()` pops the session, revokes its tickets, tells the device (`terminal.close`), enqueues `exit`, writes an audit record (`opened`/`closed` with duration; no content) and closes the session trace. Triggers: viewer closes or disconnects (`detach`), `DELETE /terminal/sessions/{id}`, device disconnect (`device_disconnected`, from the socket's `finally`, `devices.py:~875`), switch off (`switch_disabled`, `devices.py:314`), idle > 15 min **since the last viewer input** (a command printing output for 15 minutes with no keystroke is closed), age > 8 h (sweeper every 30 s), server shutdown. The route's cleanup is started first and shielded so a vanished viewer still stops the shell.

### 4.4 Device side (`pai_device/terminal.py`, read for protocol)

`pty.fork()` shell (`$SHELL`, else `/bin/bash`, else `/bin/sh`; bash gets `-l`) in `$HOME`, `TERM=xterm-256color`, `PAI_TERMINAL=1`; max sessions per device; `_allowed()` (the owner's switch as last told by the backend) is checked on open and before writing every input batch (`terminal.py:98,138`); resize clamped; the whole process group is killed and reaped on close; the agent also calls `stop_all` when the connection ends or the switch goes off (`agent.py:368,754`).

### 4.5 What is and is not recorded

Recorded: audit open/close with user, device, session, reason, seconds; a lifecycle trace per session with COUNTS and byte sizes only (`input_batches`, `input_bytes`, `output_frames`, `output_bytes`). Verified: `terminal.*` frames are skipped by frame tracing (`observability/frames.py:25`) and by the dispatcher's logging (only the type is logged at DEBUG, `devices.py:615`); `DeviceManager.send` logs a tool-call record with frame metadata only (type, request id; no `data`) for each `terminal.input` (`devices/manager.py:949-957`), so keystroke COUNT and timing exist in traces but no content.

## 5. Status with evidence

Verified: `.venv/bin/python -m pytest tests/channels tests/transfer tests/task_events tests/server/test_terminal_api.py device/tests/test_terminal.py device/tests/test_transfer.py tests/executors tests/orchestration/test_builtin_executor_retry.py tests/integration/test_task_controls.py -q -p no:cacheprovider` -> 469 passed (2026-12-11), including `tests/server/test_terminal_api.py` (gates, tickets, limits) and `device/tests/test_terminal.py` (real pty open/input/close, switch off, process-group kill; it emits a `forkpty() in multi-threaded process` DeprecationWarning). Not run: `node --test tests/admin/js/terminal_client.test.mjs`, `flutter test test/terminal`.

## 6. Claims in CLAUDE.md checked against the code

| CLAUDE.md says | Verdict |
|---|---|
| Transport is WebSocket, never SSH; second WS for the viewer; single-use 60 s ticket; login token never in a URL | Confirmed (`routes/terminal.py:108-121`, `service.py:69`) |
| Gates: `allow_terminal` (device re-checks on every open and input batch and kills shells when off), owner only incl. admins, password re-entered every session (5 wrong tries / 5 min), device connected | Confirmed (`routes/terminal.py:59-74`; `service.py:31-36`; device `terminal.py:98,138`) |
| Not a capability: chat, schedules and agents cannot reach it | Confirmed for the routes (`/terminal/*` take only `get_current_user`; no capability is registered); the capability registry itself belongs to module 01 |
| Sessions end when viewer leaves, device disconnects, switch goes off, 15 min without input, or 8 h | Confirmed (`service.py:31-32`, `_sweep` at `:93`) |
| "Nothing typed or printed is stored or logged" | Confirmed for content (4.5); metadata and counts are recorded |
| Terminal page is the one admin page with `style-src 'unsafe-inline'`; xterm.js vendored | Not checked (admin module) |

## 7. Known Limitations

1. The idle timer measures viewer input only (above).
2. The sweeper loop (`_sweep`, `service.py:93`) has no exception guard: if `end()` ever raises (for example an audit callback failure), the task dies silently and idle/8 h limits stop being enforced until restart (Low, needs verification; `end` itself catches send errors).
3. The shell inherits the agent's whole environment (`dict(os.environ, ...)`): any secret the agent holds in env (for example `PAI_PASSWORD` or an enrollment variable in a non-container setup) is visible to the shell. The shell is the owner's own by construction, so this is a note, not a finding.
4. Password lock counters are per process and in memory; they reset on restart and are not shared across backend instances.
5. `terminal.ready` is handled (`service.py` `on_device_frame`) but missing from the module docstring's frame list.

## 8. Tests

`tests/server/test_terminal_api.py`, `device/tests/test_terminal.py`; front-ends not run.

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |

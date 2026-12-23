# Live Channels and Log Tail

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-005 |
| Title | Live channels (generic control plane) and the `log.tail/1` kind |
| Module | [04 Communication](README.md) |
| Status | Approved (as built); design in `design_docs/04_communication/channels_design.md` |
| Implementation status | Verified for the server and the Python device runner (tests run 2026-12-11); the Dart subscriber was not run |
| Owner | Communication |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [`channels_design.md`](channels_design.md) (long design), [`channels_todo.md`](channels_todo.md), [message_protocol.md](message_protocol.md), [websocket_architecture.md](websocket_architecture.md), [03 remote access switches](../03_device_management/remote_access_switches.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/channels/{service,models,state,ring,transport,tickets,descriptor,schema_gen}.py`, `src/pai/channels/kinds/log_tail.py`, `src/pai/channels/schema/channels.schema.json`, `src/pai/api/routes/channels.py`, `src/pai/config/models/channels.py`, `device/src/pai_device/channels/{runner,log_tail,redact}.py` |

## 2. Problem Statement

The user wants to watch a log file on one of their devices live from the app, without the log content being stored, the device being read when nobody watches, or a slow
viewer harming the server. It is deliberately NOT a capability: chat, schedules and agents cannot start it.

## 3. Goals and Non-Goals

### Goals
- A generic channel control plane (kind descriptors, versioned) with one kind today, `log.tail/1`.
- Lines live only in a bounded in-memory ring; never on disk, in logs, traces, audit records or error messages.
- Bounded everything: items and bytes per ring, subscriber queue, per-user channels, lifetime.

### Non-Goals
- Persistence/search of logs (Files plugin, watchers), other kinds (camera, metrics are anticipated by the descriptor design only), WebRTC transport (descriptor has `transport: "webrtc"` as a value; only `ws-relay` is implemented).

## 4. Current Implementation

### 4.1 Layers

| Layer | File | Role |
|---|---|---|
| Kind descriptor | `descriptor.py`, `kinds/log_tail.py` | versioned contract (`log.tail/1`: params path/backlog_lines/follow/strip_ansi/redact_extra, item `{text, ts}`); JSON Schemas generated from the Pydantic models so they cannot drift |
| Frames | `models.py` | three discriminated unions: device->server `channel.data` / `channel.event`; server->device `channel.open|close|update|keepalive`; server->subscriber `hello|data|gap|event|state|closed`. Strict (`extra="forbid"`, strict ints/bools). Sequence numbers are assigned by the server only; the device sends a per-channel `batch` |
| State machine | `state.py` | `requested -> opening -> live -> source_lost -> closed/failed`, as data (`TRANSITIONS`); an invalid trigger is a no-op, so late timers and hostile frames cannot reach an impossible state |
| Ring buffer | `ring.py` | bounded by items (default 1000) AND bytes (512 KiB); `from_seq` inclusive; older -> exact `gap`; `from_seq > latest+1` -> error |
| Subscriber transport | `transport.py` | per-subscriber bounded queue (256); on overflow the oldest data frames become ONE `gap`; 5 overflows in 30 s closes with `too_slow`; state/event/closed frames are never dropped |
| Tickets | `tickets.py` | 256-bit one-time ticket, 60 s, stored as sha256 only, bound to user + channel, max 20 outstanding per user, burned when presented for another channel |
| Service | `service.py` | records, one lock per channel, ownership, limits, timers (`tick()` every second), device frames, state pushes |
| API | `api/routes/channels.py` | `POST/GET/DELETE /channels`, `POST /channels/{id}/ticket`, `WS /channels/{id}/stream`, `GET /devices/{id}/channels` |

### 4.2 Creating a channel (`ChannelService.create`, `service.py:159`) - the gates, in order

Feature enabled (503) -> the device is the caller's (404 for unknown or someone else's) -> remote-use switch when the request is from outside the device (`remote_access_denial`, 403) -> device online (409) -> kind chosen as the highest version supported by server, device (`agent_ready.channels`) and sink (`sink_supports`) -> params validated -> **device switch `allow_log_streaming`** (Gate B, 409) -> the Files plugin on the device (409) -> per-user limit of 3 active (409). Denials are audited (`_denied`). Gate A is the explicit user action (the app).

### 4.3 Lifecycle

The record starts `requested`; the first `attach` triggers `opening` and sends `channel.open` to the device (once, under the channel lock). The device's first `channel.data` or `channel.event` makes it `live`; a `source_error` event while opening fails it with the device's plain-words reason. `batch` numbers are enforced strictly increasing (repeat or old batch ignored; a jump over 10 000 is counted as a bad frame). Items are validated per kind; invalid ones are counted and dropped, never logged. `final: true` (snapshot, `follow: false`) closes with `snapshot_done`.

Timers (`tick`): lifetime (default 12 h), unattached expiry 60 s, open timeout 10 s, `source_lost` grace 30 s (re-opens from the latest line when the device returns), subscriber grace 30 s (live follow with no viewer closes with `no_subscribers`), device keepalive every `lease_s/3` (lease 45 s: the device stops reading if it stops hearing). Turning `allow_log_streaming` off closes every channel on that device (`streaming_disabled`, called from `devices.py:277`). Closed channels stay readable 10 min (`CLOSED_KEEP_S`).

### 4.4 Viewer socket (`channel_stream`, `routes/channels.py:103`)

Accepts, then redeems the ticket (close 4401 on failure, no reason text), attaches (4404 not found / 4409 other refusal), sends `hello` + replay + `state`, then live frames; max 3 viewers per channel. The login token is never in the URL.

### 4.5 Device side

`device/src/pai_device/channels/runner.py` (`ChannelRunner`) opens, updates and closes channels; refuses with the Files plugin's folder rules, applies per-second line/byte limits, batches every `batch_ms` (200 ms), redacts (`redact.py`, built-in patterns plus `redact_extra`, which can only add), and stops when the lease lapses. Read for protocol only.

## 5. Status with evidence

Verified on the server side: `tests/channels/` (10 files: roundtrip, security, kinds, models, ring, schema, service, state, tickets/transport, benchmark) passed within the 469-test run recorded in the [module README](README.md); `tests/channels/test_channel_benchmark.py` ran too (it is a benchmark inside the test run, no result figures were extracted). The JSON Schema and fixtures are checked by `tests/channels/test_schema.py`. Device runner: `.venv/bin/python -m pytest device/tests/test_channels.py -q -p no:cacheprovider` -> 96 passed (2026-12-11). Dart subscriber/screens: not run.

## 6. Claims checked

| Claim | Verdict |
|---|---|
| Task brief / skeleton: `src/pai/channels/` has a README | **Contradicted**: there is no README in `src/pai/channels/`; the design lives in `design_docs/04_communication/channels_design.md` and `design_docs/04_communication/channels_todo.md` |
| Lines never written to disk, logs or traces (service docstring) | Confirmed for the paths read: `on_device_frame`/`_on_data` log only channel ids and counts; `dispatch_device_frame` does not log `channel.*` frames; `observability/frames.py:25` skips them |
| "`channel.` is denied to agents" (routes docstring) | Not checked here (agent module) |

## 7. Known Limitations

1. Channel records and rings are in memory (`InMemoryChannelStore`, a `ChannelStore` protocol exists for a database store); a restart ends every channel (`server_restarted` reason exists).
2. `transport: "webrtc"` and `delivery: "buffered"` are descriptor values with no implementation behind them.
3. No server-side rate limit beyond the ring/validation bounds: a device can send up to 1000 items per frame at any frame rate; limits are device-enforced. A hostile device can fill only its own channel's bounded ring and, through it, the subscribers' bounded queues.
4. Device-supplied `ChannelEvent.detail` (<= 500 chars) is relayed to the viewer as the failure reason; it is device-controlled text (trusted-device assumption).

## 8. Tests

`tests/channels/*`, `tests/server/test_channel_stream_teardown.py`, `device/tests/test_channels.py` (96 passed), `frontend/test` (not run).

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-23 | 1.1 | A viewer is taken off the channel even when the stream's handler is cancelled while it closes | ISS-0414 |

# File Transfer Relay

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-004 |
| Title | Resumable, checksummed file relay between two of the owner's devices |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified for the backend broker and the Python device sender/receiver (tests run 2026-12-11); the Dart handler was not run |
| Owner | Communication |
| Created / Updated | 2026-12-11 / 2026-12-16 |
| Version | 1.2 |
| Related Documents | `src/pai/transfer/README.md` (feature README, kept in the code tree), [message_protocol.md](message_protocol.md), [03 remote access switches](../03_device_management/remote_access_switches.md), [01 task references](../01_orchestration/README.md) (staging) |
| Related ADRs | none yet |
| Implementation References | `src/pai/transfer/{service,builtins,staging,artifacts}.py`, `src/pai/api/routes/transfers.py`, `device/src/pai_device/transfer/{handler,client}.py`, `frontend/lib/transfer/` |

## 2. Problem Statement

"Send the trained model from my GPU server to my laptop": the two devices have no direct route to each other, both only hold an outbound socket to the backend, and the
file can be large. The backend must relay it, verify it, never let one device touch the other's files, and ask the user first when an AI requested it.

## 3. Goals and Non-Goals

### Goals
- Source -> server -> destination in resumable 4 MB-ish chunks, sha256 verified at the server and at the destination.
- Each device applies its own folder rules; the server only brokers.
- Live percent / speed / ETA pushed to the owner's devices.

### Non-Goals
- Folders (one file at a time), files over 1 GiB, persistence across a backend restart, encryption at rest (README: "use disk encryption").
- Direct device-to-device (WebRTC) transfer.

## 4. Current Implementation

### 4.1 Flow

1. `POST /transfers {to_device, path, from_device?, dest_path?}` (the app's manual send/get) or the built-in `transfer.send` capability (asks first; HIGH risk; remembered approval must pin `path` + `to_device`) call `TransferService.create` (`service.py:301`).
2. `create` checks, in order: path shape (absolute or `~`, no `..`, no NUL), different devices, both devices belong to the caller (someone else's = 404 "... device not found"), the remote-access "invoke" switch of each device unless the request comes from that device (`remote_access_denial`), both online (409), Files plugin on both when the checker is wired (409), max 5 active per user. It stores a record `requested` and sends `{"type":"transfer.upload","transfer_id","path","max_bytes"}` to the source.
3. Source device (own folder rules, regular file, size cap, sha256) calls `POST /transfers/{id}/begin {size, sha256, filename}` -> status `uploading`, creates the 0600 blob `data/transfers/<id>.part`; then `PUT /transfers/{id}/chunk?offset=N` repeatedly; `GET /transfers/{id}` tells it where to resume (`received`); then `POST .../finish`.
4. `finish_upload` checks the byte count, recomputes sha256 in a thread, fails the transfer on mismatch (422), then either moves the blob into the `ArtifactStore` (destination `server`, used by `transfer.stage`) or sets `ready` and sends `{"type":"transfer.download", transfer_id, filename, size, sha256, dest_path, max_bytes}` to the destination.
5. Destination `GET /transfers/{id}/download` (Range-capable, 1 MiB blocks, `note_download` feeds progress), verifies sha256 itself, writes with hard-link-into-place (never overwrites: `name (1).ext`, mode 0644), then `POST .../complete {saved_as}` (or `.../fail {reason}`).
6. `_finish` always deletes the blob, pushes the final view, and for done/failed/expired notifies the user through the `Notifier` (push: [notifications.md](notifications.md)). Finished records keep the newest 50 per user.
7. Server-held files (`artifact.create`, `transfer.send` with `from_device: "server"`): `_create_from_server` copies the artifact to a blob and goes straight to the download leg.

### 4.2 Authorization of device calls

`begin/chunk/finish` require the caller's `X-PAI-Device-Id` (or a device token's own id: `get_source_device_id`) to equal the transfer's source device; `download/complete` the destination; `fail` either (`_role`, `service.py:404`; `fail` at `:516`). Another user's transfer is "transfer not found" (same text for missing and not yours). Ids are `xfer_<16 hex>`, enforced by `ID_RE` before any path is formed (`_blob`, `service.py:162`). Device-scoped tokens may call the transfer endpoints ([03 enrollment](../03_device_management/device_enrollment_and_credentials.md)).

### 4.3 Limits and timers (all confirmed in `service.py:25-31`)

1 GiB per file; 16 MiB per chunk (checked on `Content-Length` and again on the body); 5 active transfers per user; 50 finished kept per user; idle 15 min (`requested|uploading|downloading`) fails; `ready` not collected within 30 min expires; sweep every 60 s; progress pushed at most once a second per transfer (`transfer.progress` frame to every connected device of the owner).

### 4.4 Views

`view`/`summary`/`timing` compute percent (each leg half), rolling 2 s speed, ETA and a one-line text; the same record is returned by `GET /transfers[/{id}]` and the `transfer.status` capability.

### 4.5 Pause and resume (2026-12-16)

`POST /transfers/{id}/pause` and `/resume` (owner's login token only: a device token cannot call them, `device_path_allowed`). `pause` (idempotent; 409 once finished) keeps the leg it stopped in (`_resume_from`), sets status `paused`, sends `{"type":"transfer.pause","transfer_id"}` to both devices and pushes a progress frame with the new status. While paused the relay moves nothing: `chunk` answers 409 and the download stream ends before its next block. The device (Python `TransferHandler`, Dart `TransferHandler`) stops between chunks on the frame, or on a 409 when the server says `paused` (a device that missed the frame), and keeps what it has: the upload resumes from `received`, the download keeps its `.part` and continues with a Range request. `resume` needs the device of the current leg online (409 "<name> is offline: it must be online to continue", the transfer stays paused) and re-sends that leg's `transfer.upload` / `transfer.download` frame; a duplicate frame for a transfer already running on the device is ignored. A paused transfer can be cancelled; it is not idle-failed, it expires after 2 h (`PAUSED_TTL`, "it was paused for too long") and still counts toward the 5 active.

**Older devices (2026-12-17, ISS-0373).** A device or app version that does not know `transfer.pause` would see the paused 409 as a failure and fail the transfer, so `pause` first checks the device moving the bytes now (the source while `requested` / `uploading`, the destination while `ready` / `downloading`; the PAI server itself always can): it must list `"transfer.pause"` in `metadata.features`, which pai-device (`DEVICE_FEATURES`) and the app (`kDeviceFeatures`) send at every registration. Otherwise the pause is refused up front with 409 "<name> needs an update to pause transfers", nothing is sent to the devices and the transfer keeps moving. Registration metadata is merged, so a device downgraded to an older version keeps the flag it once reported (rare; it then fails the transfer as before).

### 4.6 Send a file from another device (2026-12-17)

The app's Send a file dialog (boards SendFile / PhoneSendFile) has a From choice: this device (browse its allowed folders, the path crumb starts at "Home") or any other online device. For another device the file is typed as a path there, starting from the folders that device's Files plugin allows (`GET /plugins/device/{id}/<files plugin>/config`, the same lookup as the Transfers form), and To defaults to this device. Send posts `POST /transfers {from_device, to_device, path}` like the form's Get; the source device checks its own folder rules again, and approval is unchanged. The dialog cannot list folders on another device (there is no remote directory listing without running a capability there).

## 5. Status with evidence

Verified (backend and Python device): `.venv/bin/python -m pytest tests/channels tests/transfer tests/task_events tests/server/test_terminal_api.py device/tests/test_terminal.py device/tests/test_transfer.py tests/executors tests/orchestration/test_builtin_executor_retry.py tests/integration/test_task_controls.py -q -p no:cacheprovider` -> 469 passed, 2026-12-11. `tests/transfer/` (4 files: service, server-produced files, staging, and a round trip with the real device sender/receiver) and `device/tests/test_transfer.py` are in that run. Dart handler, policy, tracker and screen (`frontend/test/transfer/`): not run.

## 6. Claims in CLAUDE.md / the README checked against the code

| Claim | Verdict |
|---|---|
| "Transfer is resumable and checksummed" | Confirmed (`put_chunk` offset check `service.py:432-453`; sha256 at `finish_upload`) |
| Limits: 1 GiB, 16 MiB chunk, 5 in flight, idle 15 min, un-collected 30 min | Confirmed (`service.py:25-31`) |
| "relay copy is a private (0600) temp file, deleted when the transfer ends; leftovers removed at start" | Confirmed (`begin` `os.open(..., 0o600)`; `_finish` unlink; `start()` globs `xfer_*.part`, `service.py:140-145`). One exception: `_create_from_server` copies with `shutil.copyfile` and only then `chmod 0600` (`service.py:~392-393`), so the blob briefly has default-umask permissions inside a 0700 directory (Low) |
| "ids are `xfer_<16 hex>` so they can never be paths" | Confirmed (`ID_RE`) |
| "`transfer.*` can never be an agent tool" | Not checked here (agent module) |
| "Server pre-approval (admin tester) skips" the approval | Not checked (security/orchestration) |

## 7. Known Limitations and Findings

1. State is in memory: a restart cancels in-flight transfers and forgets history (README "Not yet").
2. `put_chunk` writes up to 16 MiB synchronously on the event loop (`with open(blob, "ab")`, `service.py:~447`) and does not serialise concurrent chunk PUTs for the same transfer; two simultaneous PUTs at the same offset could both pass the offset check. The final sha256 catches corruption, so it is a robustness issue, not an integrity one (Low).
3. The chunk route reads the whole body (`await request.body()`) before the size check when no `Content-Length` is sent (chunked encoding); the post-read check bounds the stored data but not the transient memory (Low, needs verification against uvicorn's body limits).
4. The relay copy is not encrypted at rest and the full file transits the backend; this is stated, not a defect.
5. A transfer longer than the phone's sign-in token lifetime can fail on the app (README).

## 8. Tests

`tests/transfer/test_transfer_service.py`, `test_transfer_roundtrip.py`, `test_server_staging.py`, `test_server_produced_files.py`; `device/tests/test_transfer.py` (pause tests: a paused download resumes from its part, an upload stops between chunks, a missed frame stops quietly on 409); `tests/consent/test_builtin_confirmation.py` (not run here); `frontend/test/transfer/` (not run).

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-16 | 1.1 | Pause and resume (4.5); the app's Send a file dialog chooses file, destination and sends | Transfers boards of the quiet look (PAI-FE-011) |
| 2026-12-17 | 1.2 | Pause refused up front on a device too old to know it (4.5, ISS-0373, `tests/transfer/test_transfer_service.py` pause-refusal tests, `device/tests/test_device_features.py`); Send a file from another device (4.6) | Gaps left by the pause change |

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0118 fixed: `put_chunk` writes in a worker thread and relay copies are created 0600 from the first byte; test `tests/transfer/test_private_relay_files.py`.

## Change history (2026-12-30)

- ISS-0495 fixed: a transfer's needs are checked before the plan runs (`src/pai/transfer/preflight.py`, `TaskOrchestrator._check_transfers`). `TransferService._not_ready` is the one list of them, used by `create`, the server-held path and the early check. Limit: only the first plan of a chat or voice request is checked; a transfer planned in a later stage, a schedule, an agent, a skill or a hierarchical outline still fails at its own step. Test `tests/transfer/test_transfer_preflight.py`.

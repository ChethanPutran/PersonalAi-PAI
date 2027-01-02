# pai.transfer — send a file from one of my devices to another

```
"send the trained model from my GPU server to my laptop"
  -> planner: transfer.send {path, from_device, to_device}      asks the user first (approval dialog: high risk,
                                                                 "this session" only for that exact file + destination)
  -> TransferService.create: both devices mine, online, remote-use allowed on each (or the request comes from one)
  -> {"type": "transfer.upload"}   -> source pai-device: its folder rules, regular file, size cap, sha256,
        begin -> PUT chunks (4 MB, resumable: the server says where it got to) -> finish
  -> server: size + sha256 verified -> {"type": "transfer.download"} -> destination pai-device:
        its folder rules (Files plugin; default ~/PAI Transfers), free space, Range download (resumable), sha256,
        hard-link into place (never overwrites: "name (1).ext"), mode 0644 -> complete
  -> push "arrived" / "was not sent"; the relay copy is deleted on done / failed / cancelled / expired
```

## Time and live status
Every transfer view has `percent` (each leg is half), `speed_bps` (rolling 2 s window of the current leg),
`eta_seconds`, `elapsed_seconds`, `uploaded` / `downloaded` bytes and start/finish times, plus a one-line `summary`:
*"model.bin: uploading from GPU server · 42% · 3.1 MB/s · about 40 s left (GPU server → Laptop; 12 s so far)"*,
and when done *"model.bin (1.0 GB) arrived on Laptop in 5 min 12 s, 3.3 MB/s on average as /home/me/PAI Transfers/model.bin"*.
The same view is pushed live to ALL of the owner's connected devices as `{"type": "transfer.progress", "transfer": {...}}`
(at most one a second per transfer, every status change at once; never to another user's devices). `GET /transfers`,
`GET /transfers/{id}` and the `transfer.status` capability ("how is the transfer going?") return it too.

## Safety
* A folder name in `path` / `dest_path` ("Downloads/report.pdf") is placed on the device that holds it (`pai.files.place_path` via `SecurityManager.place_device_path`) before anything is sent; a destination that cannot be placed stays as written for the device (design PAI-PLG-015, 5.6).
* Approval: `transfer.send` is a built-in that opts in (`BuiltinCapability.requires_confirmation`,
  `TaskManager.confirming_builtins`); HIGH risk in `risk/registry.py`; a remembered approval must pin `path` and
  `to_device` (`consent.binding.BOUND_PARAMETERS`). Server pre-approval (admin tester) skips it, nothing else.
* **The Files plugin must be installed and enabled on BOTH devices.** The server checks this when the transfer is
  created (`TransferService(has_files_plugin=...)`, 409 naming the device) and each device checks again
  (`pai_device.transfer.handler.transfer_refusal`, `TransferPolicy` in the app).
* **Asked before the plan runs** (`preflight.py`, ISS-0495): when a chat or voice plan holds a `transfer.send`, what its devices
  lack (remote use, online, Files plugin) becomes ONE question before any step or approval; "done" plans the whole request again.
  Not for schedules, agents, reruns, skills, hierarchical plans or later stages: there the transfer itself refuses, as before.
* Each device decides for itself what it reads/writes: ONLY the folders allowed in its Files plugin (minus denied
  folders, nothing written when read-only), never ~/.ssh, ~/.aws, /etc, /proc ...; symlinks are resolved first.
  There is no default-folder fallback (watches still have one). The only exception is PAI's own storage: the inbox
  (`~/PAI Transfers`) for received files, and on a phone the app folders / cache. Only regular files, one at a time.
* Integrity: sha256 computed on the source, verified by the server after upload AND by the destination after download.
* Limits: 1 GiB per file, 16 MiB per chunk, 5 transfers in flight per user, idle 15 min fails, un-collected 30 min expires.
* Only the transfer's source device may upload and only its destination may download (`X-PAI-Device-Id`), always as
  the owner; another user's transfer is a plain "not found"; ids are `xfer_<16 hex>` so they can never be paths.
* `transfer.*` can never be an agent tool.
* The relay copy is a private (0600) temp file under `data/transfers/`, deleted when the transfer ends; leftovers
  from a restart are removed at start. It is NOT encrypted at rest (use disk encryption on the server) and travels
  over whatever the API runs on (use HTTPS).

## Manual send (no chat)
The app's Transfers screen has a **Send a file** section: Browse (system file picker), choose one of your other
online devices, Send -> `POST /transfers {to_device, path}` (from = the calling device, `X-PAI-Device-Id`). The user's
own choices are the approval, so no dialog; everything else is unchanged (both devices yours + online, remote-use
switches, each device's folder rules and plain-words refusals). On a phone the picked file sits in the app's cache
folder, which is allowed as a send root for that reason.

**Get a file** (same screen, "Get" switch): pick another online device, type the full path of ONE file on it, choose where
to save it on THIS device (the folders its Files plugin allows, the default inbox, or a typed path) ->
`POST /transfers {from_device, to_device: this device, path, dest_path}`. Same rules as a send: the source device applies
its own folder rules and refuses what it may not read; the request comes from the destination, so only the source's
remote-use switch matters. The list is split into *In progress* and *History* (Sent / Received / Failed filters, direction
from this device's side). History is what the server still holds (last 50 finished per user, in memory).

**Only what you have access to.** "Browse" on the Transfers screen opens PAI's own file browser
(`frontend/lib/ui/transfers/accessible_file_picker.dart`) instead of the system picker. It applies the same
`TransferPolicy.refusal` the transfer itself uses: allowed folders open, everything else (not allowed, denied, system and
secret folders, or no Files plugin) is listed greyed out with a lock and the reason, never hidden and never tappable.
"Save in" works the same way: the destination's allowed folders can be chosen; its denied folders are listed locked, and a
read-only device locks them all. The destination's own device still re-checks on arrival.

## Which devices
* `pai-device` (Linux / server): `device/src/pai_device/transfer/`.
* The PAI app (Android phone and Linux desktop): `frontend/lib/transfer/` (same frames, same rules): a Dart
  `TransferHandler` (send / receive, resumable, sha256 both ends, never overwrites), `TransferPolicy` (the Files plugin's
  allowed / denied folders + read-only, plus PAI's own folders; no default folders), and a
  **Transfers screen** (Agents tab > swap icon, with a badge for running ones) fed by the live `transfer.progress` frames.
  Received files go to the app's folder on a phone (`Android/data/<app>/files/PAI Transfers`) or `~/PAI Transfers` on a
  desktop unless the sender names a folder the Files plugin allows. To send FROM a phone's shared storage (Downloads,
  DCIM...) allow that folder in the Files plugin settings and turn on "All files access".

## Staging for task references
With `orchestration.task_reference_file_staging` on, a task that takes a file from an earlier task but runs on another device
triggers a real `transfer.send` (approval and all) before it runs; see `staging.py` and design_docs/01_orchestration/dag_planner/task_references_design.md section 21.

## Files held for server-side tasks
`transfer.stage` (asks first) copies a device's file to the server's `ArtifactStore` (`artifacts.py`, `data/artifacts/`, 1 h, owner only);
the transfer is the upload leg only. Used by task references when a server-side capability (`artifact.inspect`) takes a file. Held files survive a server restart until their hour is up (a `art_<id>.json` sidecar next to each file; a bad or expired one is removed at start). Large texts between two steps (`tasks/kept_values.py`) are in the same store, with a quota of their own.

## Pause and resume
`POST /transfers/{id}/pause` / `/resume` (owner only). Paused = nothing moves (chunk 409, the download stream ends); the
devices get a `transfer.pause` frame, stop between chunks and keep what they have; resume re-sends the current leg's frame
(its device must be online) and the leg continues from the last confirmed byte. A paused transfer expires after 2 h. The
app's Transfers screen has Pause / Resume per row (desktop) and Pause all / Resume all (phone).
Only a device that reports `"transfer.pause"` in its registration `metadata.features` (pai-device and the app do)
can be paused while it moves the bytes; an older one gets 409 "<name> needs an update to pause transfers" and the
transfer keeps going (it would otherwise take the paused 409 for a failure).

## Not yet
* One file at a time (zip a folder first), 1 GiB cap, state is in memory (a server restart cancels what was in flight).
* A phone has no free-space pre-check (a full disk fails the transfer with a plain message); a transfer longer than the
  sign-in token's lifetime can fail on the phone (the Python device re-logs in; the app does not yet).

Tests: `tests/transfer/` (service, HTTP, and the real device sender/receiver round trip), `device/tests/test_transfer.py`,
`frontend/test/transfer/` (Dart handler, policy, tracker, screen),
`tests/consent/test_builtin_confirmation.py`.

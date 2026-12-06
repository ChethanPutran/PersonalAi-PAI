# Channels (log tail): TODO

Design: [`channels-design.md`](channels-design.md). Work on its own branch from `voice-enabled-features`, one PR per
phase (pushes to `voice-enabled-features` go through a PR; titles follow `scripts/check_commit_msg.py`).
Every phase leaves `.venv/bin/python -m pytest tests device/tests -q` and `flutter test` green.

## Phase 0: settle the design (before any code)
- [ ] Answer the open questions in section 14 of the design (consent gate, redaction scope, persistence, web, helper package).
- [x] PR #38 (Files plugin required for transfers) is merged into `voice-enabled-features`; phase 3 reuses its path rules.
- [ ] Decide the limits table (design section 7) and the failure-context defaults (design 8.2); defaults are fine to start.
- [ ] Optional: a one-line link from `docs/` index / root README to the design (phase 6 does the final linking).

## Phase 1: server control plane (no device, no app)
- [ ] `src/pai/channels/models.py`: `Channel`, `ChannelState`, frame models (`ChannelOpen`, `ChannelData`, `ChannelEvent`, subscriber frames).
- [ ] `src/pai/channels/ring.py`: bounded ring buffer by items AND bytes, server-assigned `seq`, `read_from(seq)` returning data + gap.
  - Tests: bounds hold under load, gap reported when `from_seq` is too old, `from_seq` in the future is an error.
- [ ] `src/pai/channels/kinds/__init__.py`: `ChannelKind` protocol + registry (`validate`, `authorize`, `limits`, `backlog`).
- [ ] `src/pai/channels/kinds/log_tail.py`: param validation (absolute path, no `..`, no NUL, `backlog_lines` 0..1000, `follow` bool, redaction pattern checks reused from `pai.watch.models`).
- [ ] `src/pai/channels/service.py`: create / get / list / attach / detach / close; state machine; per-user and per-channel limits;
      30 s reconnect grace, 60 s unattached expiry, 12 h lifetime, `source_lost` grace; injectable clock.
  - Checks on create, in this order: device is the user's (else "not found"), `remote_access_denial(kind="invoke")`, device online,
    device lists the kind, Files plugin on the source (409 naming the device), limits.
  - Audit: open / close with user, device, path; never content.
- [ ] `src/pai/channels/transport.py`: `Transport` protocol and `WsRelay`; subscriber send queue with drop-oldest + `gap` frame.
- [ ] Snapshot sessions (`follow: false`): close with `snapshot_done` after the backlog, no grace timers, count toward the per-user limit only while running.
- [ ] Config: `channels:` group in `src/pai/config/` + `config/config.yaml`; `pai-validate-config` passes.
- [ ] Tests (`tests/channels/`): state machine with fake clock, limits, ownership = not found, grace timers, slow subscriber cannot stall others, audit has no content.

## Phase 2: API
- [ ] `src/pai/api/routes/channels.py`: `POST /channels`, `GET /channels`, `GET /channels/{id}`, `DELETE /channels/{id}`, `GET /devices/{id}/channels`.
- [ ] `WS /channels/{id}/stream?from_seq=`: authenticate like other WebSockets, re-check ownership on connect, `hello` then replay then live.
- [ ] Device frame dispatch: route `channel.data` / `channel.event` from the device WebSocket to `ChannelService` (same place as `watch.report`).
- [ ] `channel.state` pushes to the owner's connected devices (like `transfer.progress`).
- [ ] Wire `ChannelService` into `app_context.py` and its lifecycle (`initialize` / `shutdown`: close all channels with `server_stopping`).
- [ ] Never expose `channel.*` as agent tools: add to `agent.tools.DENY_PREFIXES`; test it.
- [ ] Tests: routes (401, 404 for another user, 409s with plain messages), WebSocket replay and resume, restart closes channels.

## Phase 3: device reader (`pai-device`)
- [ ] `device/src/pai_device/channels/log_tail.py`: pure bounded reader (backlog from the last 64 KiB, follow by `stat` polling at 250 ms,
      partial-line handling, line cap, UTF-8 replace, ANSI strip, redaction, rotation / truncation / missing-file events, rate limiter with `dropped`).
- [ ] `channel_path_refusal`: Files plugin installed and enabled, only allowed folders, no default fallback, never secrets/system folders;
      share code with `transfer_refusal` (move the common part to `pai_device/path_policy.py`).
- [ ] Snapshot mode in the reader: one bounded backlog read, then `snapshot_done`; `file_missing` ends it with a plain message.
- [ ] `device/src/pai_device/channels/runner.py`: handle `channel.open` / `channel.close`, one task per channel, bounded batching (200 ms),
      stop reading when closed or the WebSocket drops, re-validate every spec, enforce the device's own remote-use switch.
- [ ] Advertise `"channels": ["log.tail"]` in the capability report / `connected` handling; bump the agent version via `[tool.pai.versions]` + `pai-sync-versions --write`.
- [ ] Log "log tail of <path> started by <device>" and "stopped" lines.
- [ ] Tests (`device/tests/test_channels.py`): rotation, truncation, partial and over-long lines, binary garbage, ANSI, redaction (default set + custom),
      rate limiting and `dropped`, snapshot mode (backlog only, then done), file missing then back, symlink out of the allowed folder, no Files plugin, no allowed folder, secret folder.

## Phase 4: round trip and hardening (server + real device runner)
- [ ] `tests/channels/test_channel_roundtrip.py` like `tests/watch`: create -> attach -> device emits -> subscriber receives -> close.
- [ ] Reconnect with `from_seq`, `gap` when the ring buffer moved on, device offline -> `source_lost` -> back, device offline too long -> closed.
- [ ] `tests/leaks/`: a hot loop of lines keeps memory flat (await the event bus queue each step).
- [ ] Security tests, one per rule in design section 9, each asserting the plain-words message.
- [ ] Rate and size abuse: device sends oversized frames / wrong channel id / another user's channel id -> ignored and logged, never crashes the service.
- [ ] Tracing spans and counters (`channel.open`, `channel.attach`, `channel.close`; active, frames, dropped, gaps, overflows).

## Phase 5: Flutter app
- [ ] `frontend/lib/channels/`: `ChannelApi`, `ChannelSession` (subscriber WebSocket, bounded buffer in the UI, reconnect with `from_seq`, gap handling).
- [ ] `frontend/lib/ui/channels/log_tail_screen.dart`: follow / pause, wrap toggle, copy, dropped-lines and rotated banners, "live" indicator, Stop.
- [ ] Snapshot vs live choice in the start dialog ("last N lines" / "follow").
- [ ] Entry points: Devices screen (pick a device, then a file from the Files plugin's allowed folders or typed path), and from a watch card.
- [ ] Explain refusals in plain words (no Files plugin, remote use off, device offline, agent too old to support it).
- [ ] Virtualised list (the screen can hold thousands of lines; see the frontend TODO on lazy loading).
- [ ] Tests: `ChannelSession` with a fake WebSocket, screen behaviour, goldens only if the layout is stable (`flutter test test/ui --update-goldens --plain-name ...`).
- [ ] `flutter analyze` clean.

## Phase 5b: post-mortem for failed jobs (watch integration, design 8.2)
- [ ] `src/pai/watch/models.py`: `context_on_failure` (bool, default false), `context_lines` (default 20, max 50); mirror on the device (`device/.../watch/checks.py`).
- [ ] Device: on `error` or process exit, capture the last `context_lines` of the watched log through the same path policy and redaction as a channel;
      caps 4 KiB per line, 16 KiB total; send once with the final report (repeat like the final report does until acknowledged).
- [ ] Server: store the context with the sample (`src/pai/watch/store.py` + migration), delete after `retention_hours` (default 48);
      `watch.status` shows it; confirmation text of `watch.create` states that log lines will be kept.
- [ ] Never give the context to an LLM prompt or memory (untrusted data): `PromptGuard` / `MemoryGuard` tests.
- [ ] App: **Show log** on a watch card opens a snapshot (finished/failed) or a live channel (running) on the watch's log path.
- [ ] Tests: context captured and redacted, caps enforced, retention expiry, off by default, another user's watch = not found, path policy refusal.
- [ ] Document the "not covered" cases in the UI text (no watch and rotated log, terminal-only output, unknown exit code).

## Phase 6: docs and release
- [ ] `src/pai/channels/README.md` (wire protocol, limits, safety), like `src/pai/watch/README.md`.
- [ ] `CLAUDE.md`: a "Channels" section (what it is, the safety rules, the test command).
- [ ] Root `README.md` docs table: link the design and the channel README.
- [ ] Update `src/pai/watch/README.md`: failure context (opt-in, retention, privacy) and the Show log link.
- [ ] Add the live log viewer to the user guide / Help text; mention it in the watch README ("Not yet": live lines).
- [ ] Run end to end on a real server device and a phone; record the result in the PR.

## Later (not part of this work)
- [ ] Web log viewer (same subscriber WebSocket).
- [ ] `process.status` kind: push the existing watch samples to subscribers (no new device code).
- [ ] inotify instead of polling on Linux; `journalctl -u` as a second `log.tail` source (needs an explicit, bounded design: it runs a command).
- [ ] Persist channel records so the app can restart a stream after a server restart.
- [ ] Extract the helpers shared with transfers (ownership, remote-access gate, plugin requirement, limits, state pushes) into one place.
- [ ] Transfer abstraction ("kinds" for file / folder), its own design and branch.
- [ ] Media channels over WebRTC (video, screen sharing): signalling slot is reserved; needs capture plugins, consent model, TURN (design section 11).
- [ ] Direct device-to-device transport.

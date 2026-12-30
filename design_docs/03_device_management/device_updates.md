# Device and Backend Updates

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-008 |
| Title | Signed self-update of the device agent, backend relay and plugin auto-update |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (trust model Verified by running adversarial manifests and archives; plugin artifacts are unsigned; no end-to-end install against a real release was run) |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-30 |
| Version | 1.1 |
| Related Documents | [device_agent_package.md](device_agent_package.md), [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md), `device/src/pai_update/README.md` (trust model, key setup) |
| Related ADRs | none yet |
| Implementation References | `src/pai/updates/service.py` (`UpdateService`), `plugin_installer.py` (`PluginRegistryInstaller`), `src/pai/api/routes/updates.py`, `src/pai/config/models/update.py`, `device/src/pai_device/updater.py` (`DeviceUpdater`, `silent_update`, `cli`), `device/src/pai_update/` (`manager.py`, `source.py`, `verify.py`, `launcher.py`, `sidecar.py`, `trusted_keys.json`) |

## 2. Problem Statement

Agents run on machines the project does not control. They must update themselves and their plugins without trusting GitHub,
the network or the backend, and must roll back a version that fails to start.

## 3. Goals and Non-Goals

### Goals
- Ed25519-signed manifests are the only trust anchor; artifacts accepted only against the signed sha256 and size.
- No trusted key configured means nothing is installed.
- Plugin updates applied silently only when the plugin's capabilities do not change.

### Non-Goals
- Building and signing releases (CI workflows, `pai-update-tool`). Android app updates (frontend module). Plugin release/immutability rules (plugin system module).

## 4. Current Implementation

### 4.1 Shared engine `pai_update`

Used by the backend (`pai.updates`), the device agent, the Docker sidecar (`pai-updater`) and ported to Dart with shared test vectors. Flow: poll with jitter, verify signature (key id known and not revoked, threshold, channel, expiry, non-decreasing `sequence`), choose, download, verify sha256+size, install, restart, confirm healthy or roll back and never retry that version. `device/src/pai_update/trusted_keys.json` currently lists one key (`47e69bc7e6bf6b3f`) and no revocations.

### 4.2 Device agent (`DeviceUpdater`)

Started from `DeviceAgent.run`; failures never stop the agent. Settings from environment: `PAI_UPDATE_ENABLED` (true), `PAI_UPDATE_CHANNEL` (stable), `PAI_UPDATE_INTERVAL_HOURS` (6), `PAI_UPDATE_AUTO_PLUGINS` (true), `PAI_UPDATE_REPOSITORY`.
- **agent itself**: a `VenvInstaller` slot exists only when started under `pai-update-launcher` (`LAUNCHER_ENV=1`); after install the agent sets exit code 75 and stops so the launcher starts the new version; health probe = device id and token present. Without the launcher the update is only reported.
- **manifest source**: the backend relay `GET /updates/manifest?channel=` first, GitHub directly as fallback; the signature is verified on the device either way.
- **plugins**: every ~6 h (first pass after 120 s) `GET /plugins/updates?device_id=`; an item is applied only if `silent_update` (update available, not blocked, no capability added/removed/changed) and per-plugin policy `auto_install` is not false, and the plugin is installed locally; it runs under `_plugin_lock` and reports through `report-install`.
- CLI `pai-device update status|check|install|rollback [component]` works offline from local state and talks to GitHub directly.

### 4.2a Linux desktop app (`pai-desktop-update`, `pai_update/desktop.py`)

The Flutter bundle lives in slots under `$PAI_APP_ROOT` (default `~/.local/share/pai-app`, `app/current -> slots/<v>`), channel from `PAI_UPDATE_CHANNEL`. `launch` (the menu entry) applies a staged update, starts the app, downloads in the background and confirms after it stayed up. `install` updates to the newest release; **with nothing installed it does the first install** (`UpdateManager.bootstrap("app")`: same signed manifest, sha256 + size, safe extraction) and writes the menu entry, so `setup --from <bundle> --version X` (adopt a bundle by hand) is optional. A first install has no earlier version to roll back to, so it is confirmed at once, as after `setup` (left pending, it would only block the next `install` until the app had been started). The menu entry's `Exec=` is the command on PATH, else the running script's absolute path (a venv script is often not on PATH), prefixed with `env PAI_UPDATE_CHANNEL=<channel>` when the channel is not `stable` (the menu does not carry the shell's environment), and it carries `StartupWMClass=com.example.pai_mobile` so the dock matches the window.

### 4.3 Backend (`UpdateService`)

`update:` config (`UpdateConfig`). Manages `plugin:<id>` for plugins installed in the registry folder (`PluginRegistryInstaller`: extracts a `registry.tar.gz` to staging, checks id and version against the signed release, one rename into place, never overwrites an existing version folder, rollback only removes folders it marked `.pai-update`) and `backend` itself only under the launcher (Docker uses the `pai-updater` sidecar). It audits `update.installed|failed|rolled_back` and admin requests. Routes: `GET /updates/manifest` (any logged-in user, 404 `relay_disabled` when off, cached `relay_cache_seconds`), admin `GET /updates/status`, `POST /check|install|rollback`.

## 5. Known Limitations

- **The relay does not work for device-credential agents.** `GET /updates/manifest` is not in `_ALLOWED` of `device_scope.py`, so `AuthMiddleware` answers 403 `device_scope`; `DeviceUpdater._build_source` catches the HTTP error and silently falls back to GitHub (INFO log "update relay unavailable"). The relay's stated purpose ("devices that cannot reach GitHub still get it") is not met for managed containers. Confirmed by reading the allow-list and middleware; not exercised by a test.
- `emit` of the device updater only logs; nothing reports update results to the backend (the backend knows an update happened only via the new `app_version` at the next register).
- `DeviceUpdater._healthy` only checks that a device id and token exist, not that the WebSocket connected.
- The agent updates itself only under the launcher; a plain `pip install` agent never self-updates (documented).
- The trust model depends on the signing key's custody (operator process in `pai_update/README.md`), not verifiable from code.

## 6. Implementation Tasks / Acceptance (for follow-up)

- Add `GET /updates/manifest` to the device allow-list with a test, or document that managed containers use GitHub.
- Health probe on WebSocket connect.

## 7. Implementation Status and Verification

Implemented. Run 2026-12-11: `device/tests/update/*` (core, desktop, installers, launcher, manager, policy/state/source, publisher, review fixes, vectors, device updater) are inside the 489-pass device run; `tests/update/test_server_updates.py` is inside the 26-pass run (`tests/plugins/test_remote_access.py tests/server/test_account_and_remote_access_api.py tests/update`). No real release, key or launcher restart was exercised.

## Deep audit 2026-12-11

Evidence in [device_agent_deep_audit.md](device_agent_deep_audit.md) section 4.3 (`verify_manifest`, `TrustStore`, `safe_extract_tar`, `HttpSource` were run with generated keys and hostile inputs).

- Unsigned, wrongly signed, tampered, wrong-channel, expired, replayed (older sequence), revoked-key, duplicate-signature, schema-too-new and oversize manifests are refused; a release not newer than the installed one is never a candidate (no downgrade); hostile archives (`..`, absolute, symlinks, hardlink, fifo, duplicate, bomb) are refused, setuid dropped; wrong sha or size refused; non-https, other hosts, userinfo tricks and redirects to other hosts refused. Status upgrade for the engine: Verified by running (the end-to-end install against a real release was still not run).
- With the committed key `47e69bc7e6bf6b3f` (`trusted_keys.json`) signed updates are live. A signing key leak is handled by the `revoked` list only.
- Gaps: `CLOCK_SKEW_SECONDS` (`crypto.py:33`) is never used, so there is no clock tolerance; an equal sequence is accepted (intended); wiping `state.json` resets the replay floor (stale but unexpired manifests accepted, no downgrade); `/updates/manifest` is not on the device-token allow-list (`security/tokens/device_scope.py` list has `/plugins/updates` but no `/updates/manifest`: ISS-0019 CONFIRMED by reading).
- Plugin artifacts are not part of the signed engine: only the `agent` installer exists on the device (`updater.py:111-113`), and plugin auto-update (`update_plugins_once`) installs the backend's version silently when the capability set is unchanged, verified only by the backend's checksum.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-30 | 1.1 | Desktop launcher: only the first launcher updates and counts starts (a file lock). The app is single instance, so a second start exits at once, which must not count as a failed start and roll a good update back | ISS-0506 |

**Change 2026-12-30 (ISS-0503):** `pai-desktop-update install` on a machine where the app was never set up printed "already up to date" and did nothing. Cause: `select_updates` (`policy.py`) skips a component whose installed version is `None`, so there was never a candidate. Change: `_oneshot` calls `_first_install` (`UpdateManager.bootstrap`) when `SlotInstaller.current_version()` is `None`, confirms it at once (nothing to roll back to; pending, it blocked the next `install`), then writes the menu entry; the entry falls back to the running script when the command is not on PATH, keeps a non-default channel in `Exec=` and sets `StartupWMClass`. Tests: `device/tests/update/test_desktop.py` (`test_install_with_nothing_installed_does_the_first_install`, `test_install_after_the_first_install_updates_as_before`, `test_an_update_right_after_the_first_install_is_not_blocked`, `test_first_install_with_no_release_for_this_machine_says_so`, `test_menu_entry_falls_back_to_the_running_script_when_not_on_path`, `test_desktop_entry_keeps_a_non_default_channel`).

**Change 2026-12-22 (low-severity issue pass):** ISS-0019/0166: `GET /updates/manifest` is on the device-token allow-list (`device_scope.py`; test in `tests/security/test_device_token_guard.py`); `CLOCK_SKEW_SECONDS` deleted, the expiry check stays exact (fail closed).

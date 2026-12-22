# Device Agent Deep Audit (2026-12-11)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-010 |
| Title | Deep audit of the device agent: invoke path, plugin install, update trust, terminal, transfer, watch, crash reports |
| Module | [03 Device management](README.md) |
| Status | Audit record (findings open; no source was changed) |
| Implementation status | Verified for the behaviours listed with a repro (section 4); Unverified items are marked |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [remote_execution.md](remote_execution.md), [device_agent_package.md](device_agent_package.md), [device_updates.md](device_updates.md), [crash_reports.md](crash_reports.md), [remote_access_switches.md](remote_access_switches.md), [server_plugin_adversarial_tests.md](../02_plugin_system/server_plugin_adversarial_tests.md), [issue verification](../00_project_foundation/issue_verification_2026_12_11.md) |
| Related ADRs | none yet |
| Implementation References | `device/src/pai_device/agent/agent.py`, `plugins.py`, `transport.py`, `terminal.py`, `path_policy.py`, `files_policy.py`, `plugin_config_store.py`, `transfer/handler.py`, `watch/checks.py`, `watch/policy.py`, `crash.py`, `agent/notifications.py`, `sandbox/`, `device/src/pai_update/` (`crypto.py`, `verify.py`, `source.py`, `policy.py`, `manager.py`, `settings.py`, `trusted_keys.json`) |

## 2. Problem Statement

The first audit pass read the device agent at overview level. This pass reads it line by line and runs adversarial input against
it: fake backend frames against `DeviceAgent`, hostile packages against `DevicePluginManager`, forged manifests against
`pai_update`, and hostile specs and paths against watch, transfer, terminal and path policy. The adversarial runs against the
server-device plugins are in [server_plugin_adversarial_tests.md](../02_plugin_system/server_plugin_adversarial_tests.md).

## 3. Method and evidence base

- `device/tests`: `489 passed, 1 skipped in 85.54s` (run 2026-12-11, `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest device/tests -q -p no:cacheprovider`).
- `plugin_registry/tests/plugins/files_server plugin_registry/tests/plugins/system_server plugin_registry/tests/plugins/git_server plugin_registry/tests/plugins/docker_server plugin_registry/tests/registry/test_registry_server_ops_shared.py plugin_registry/tests/plugins/shell_server`: `60 passed in 3.04s`.
- Eight scratch scripts (kept outside the repository, in the audit scratch folder) drove the real classes in-process with temp directories:
  `t1_invoke.py` (agent frame handler), `t2_install.py` (package, id and checksum handling), `t6_watch_crash.py`, `t7_misc.py`
  (path policy, config store, terminal, transfer), `t8_update.py` (signed manifests, archives, URL policy), and the plugin scripts.
  Every result below says whether it was run (`ran`) or only read (`read`).
- Not run: a real WebSocket to a real backend, a real Chromium (playwright is not installed), a real release download, Android.

## 4. Findings

### 4.1 Invoke path (frames, switches, timeouts, cancel, idempotency)

| # | Behaviour | Result | Evidence |
|---|---|---|---|
| 1 | Which frame types run a capability | Only `invoke` and the legacy `task`, and only with a truthy `request_id` and `capability`; `task.*`, `plan.*`, `schedule.*`, `agent.*`, `transfer.progress`, `managed_server.*` events are ignored by prefix | read `agent.py` `_handle_ws_message` (line 539 for the ignore-list, `_handle_task` for dispatch) |
| 2 | `allow_remote_invoke` re-check | Confirmed. `_is_remote(source_device_id)` is true when the field is missing or differs from this device; remote + switch off returns a `result` frame with `success: false` and the message "Remote plugin use is turned off on this device." The switches start `False` and only the `connected` and `device.remote_access` frames set them; garbage is ignored | ran `t1_invoke.py`: remote and "no `source_device_id`" both refused; existing test `test_device_remote_access.py` |
| 3 | Device-side permission re-check (CLAUDE.md: "the device still re-checks before every invoke") | Partly. The agent applies only the owner's per-plugin FOLDER settings (`_enforce_plugin_config`, `PathPolicy`). It has no knowledge of the reported permission states (`denied`/`pending`); those are checked by the Android/native layer or not at all for Python plugins on Linux. For a Python plugin the "permission re-check" means: folder policy, nothing else | read `agent.py` `_enforce_plugin_config`; grep for `permission` in `device/src/pai_device/agent` finds only the report path |
| 4 | Frame validation | Weak but fail-safe. A list as `capability` raises `TypeError: unhashable type` inside the try block and comes back as an `ok:false` result; `parameters` as a list or string is passed through and fails inside the plugin or `PathPolicy.check` (which then returns an error result). No schema validation of `parameters` on the device | ran `t1_invoke.py` |
| 5 | Dispatch is sequential | `_ws_message_loop` awaits `_handle_ws_message`, which awaits `_handle_task`, so ONE slow invoke holds the receive loop. A 2 s plugin delayed a `ping`/`pong` by 2.0 s; terminal, channel, watch, transfer and `plugin.config` frames queue behind it. (Heartbeats are a separate task and keep flowing.) | ran: `order = [(2.0, 'result', 's1'), (2.0, 'pong', None)]` |
| 6 | No timeout on a device-side invoke | No `wait_for` anywhere on the device path; the adapter lock serialises calls to one plugin, so a hung plugin call blocks every later call to that plugin forever. The only bound is the backend's wait | read `plugins.py` `PythonPluginAdapter.invoke`, `DevicePluginManager.invoke` |
| 7 | Synchronous `plugin.invoke` blocks the event loop | A plugin whose `invoke` is a plain `def` runs on the loop thread: a 1.5 s `time.sleep` stopped all agent tasks (heartbeat, WS, sync) for 1.5 s. Python server plugins shipped here use `asyncio.to_thread`, so they are fine, but third-party ones are not protected | ran: ticker timestamps `[1.5, 1.7, 1.9, ...]` |
| 8 | `control` frames (cancel/pause) | CONFIRMED ISS-0017. A `{"type":"control","request_id":...,"operation":"cancel"}` frame falls through to `logger.warning("Unhandled WS message")`. No ack is sent and nothing is cancelled | ran: frames sent `[]`, log `Unhandled WS message` |
| 9 | Idempotency | CONFIRMED ISS-0018. The same `request_id` + `idempotency_key` delivered twice (attempt 1 and 2) ran the plugin twice and sent two results (plus the earlier refusal, 3 frames in the run). There is no recent-key cache and `attempt` is never read | ran `t1_invoke.py`: "plugin ran 2 times" |
| 10 | Result shape | Remote refusal carries `success: false` and `error`; the unknown-capability and plugin-failure results carry neither `success` nor top-level `error`. A backend that reads `success` first sees them differently | ran |

### 4.2 Plugin install, upgrade, uninstall

| # | Behaviour | Result | Evidence |
|---|---|---|---|
| 11 | Hostile package members | Safe. `../x`, absolute names, symlinks and hardlinks are refused before extraction; extraction uses `filter="data"` and a 512 MB cap. A package with a valid member installs | ran `t2_install.py`: 4 refused, 1 installed |
| 12 | `plugin_id` / `version` are not validated | The id and version from the `plugin.install` frame become `plugin_root / plugin_id / version` and, on uninstall, `shutil.rmtree(plugin.dir.parent)`. `install("../../escaped", "1", ...)` wrote `escaped/1/{plugin.py,manifest.json,.deps-installed}` OUTSIDE the plugin root. After `install("..", "v9")`, `uninstall("..")` removed everything under the parent of the plugin root: the listing of the fake home was `[]` and `state/device_id` was gone. The manifest `id` is never compared with the frame `plugin_id`. Trust boundary: needs a malicious or compromised backend (who can already ship code), so Medium, but it turns "install a plugin" into "delete the agent's whole home" | ran `t2_install.py` |
| 13 | Checksum is optional | CONFIRMED (device side) ISS-0025. With no `checksum` field, or an empty one, `_install_plugin` installs and records `sha256: None`; a wrong checksum is refused (`SHA256 mismatch`); a right one installs. The backend packager always computes one (`src/pai/plugins/packager.py:88`), so a missing checksum needs a backend that skips it: unverified whether any code path does | ran `t2_install.py`: "no checksum field -> INSTALLED, sha recorded: None" |
| 14 | `print()` of the version info dict | Still present (`agent.py:1239`: `print(f"  - vinfo: {vinfo}")` including download URLs) | read |
| 15 | Failed upgrade leaves a broken plugin | `DevicePluginManager.install` stops and forgets the running version, unpacks the new one, registers it, then starts it. When the new version raises on import, the registry holds the NEW version, stopped (`has: True, running: False, version: 1.1.0`) and the old directory is still on disk. There is no rollback to the previous version; the user's working plugin is down until a later sync reinstalls something | ran `t2_install.py` |
| 16 | Plugin code runs in the agent process | Confirmed by reading: `importlib` `exec_module` in-process, `sys.modules` registration, no sandbox, `ctypes.CDLL` for native. The only controls are the per-plugin `PathPolicy` (before invoke) and the checksum | read `plugins.py` |
| 17 | Plugin artifacts are not signed | The signed-update engine (`pai_update`) covers the agent (installer `agent` only, `updater.py` 111-113). Plugin artifacts, including the SILENT auto-update (`update_plugins_once`, applied without asking when the capability set is unchanged and `plugin:<id>` policy does not disable it), rely on the backend's checksum over TLS. A plugin update with identical capabilities can change its code | read `updater.py` `update_plugins_once`, `silent_update` |
| 18 | Sync loop installs from backend state | `_sync_once` installs, reinstalls (version or sha drift) and uninstalls local plugins the backend does not list, without looking at `remote_access.install` (that switch gates only frames carrying `requested_by_device`). The backend is the authority for "own" installs; consistent with [remote_access_switches.md](remote_access_switches.md), but the doc should say so | read `_sync_once` |

### 4.3 Update trust model (`pai_update`)

Forged and replayed manifests were run against `verify_manifest` with generated keys (`t8_update.py`). Results (A = accepted, R = refused):

| Case | Result |
|---|---|
| Valid, correct key | A |
| No signatures; signed by an untrusted key; 1 bit flipped in the payload; signature without the domain prefix; evil signature labelled with the trusted key id; empty trust store; revoked key; threshold 2 with the same key twice; schema 99 inside a validly signed payload; oversize envelope; wrong channel | R |
| Expired by 1 s, and by 1 hour | R (see 4.3.1) |
| Sequence 10 after last seen 11 | R (`ReplayError`) |
| Sequence equal to the last seen | A (intended: idempotent re-fetch) |
| Older signed manifest when the local state was wiped (`last_sequence` 0) | A (bounded by `expires_at`, 30 days by default) |
| Threshold 2 with two distinct keys | A |
| Installed 1.3.0, manifest offers 1.2.0 (downgrade) | not a candidate, no rejection recorded |
| Hostile archives (`..`, absolute, symlink out, absolute symlink, hardlink, fifo, dir-symlink swap, duplicate member, over `max_files`) | R; setuid bit dropped (0o4755 extracted as 0o755), group/other write cleared |
| Artifact: wrong sha, wrong size | R; `size=None` skips the size check (callers always pass the signed size) |
| URLs: `http://`, other host, `github.com.evil.com`, `github.com@evil.com`, `file://`, IP literal, redirect to `evil.com` | R; `https://GITHUB.com` and `https://github.com:8443/` and `https://user@github.com/` accepted (same allow-listed host) |

Conclusions: an unsigned, mis-signed, tampered, wrong-channel, expired, replayed or downgraded AGENT release cannot be accepted by
the logic that was run. With no trusted key nothing installs. The project's public key `47e69bc7e6bf6b3f` is committed
(`trusted_keys.json`), so signed updates are live, not fail-closed-empty as the README setup section implies.

4.3.1. `CLOCK_SKEW_SECONDS = 24 * 3600` (`crypto.py:33`) is defined with the comment "devices with a wrong clock must not be locked out" but nothing uses it: `verify_manifest` compares `expires_at < now` exactly. Confirmed by running (1 h past expiry is refused) and by grep. A device clock ahead of the signer's by more than the remaining validity sees every manifest as expired (fail closed, no update).

4.3.2. A freshly wiped `state` file resets the sequence floor; an attacker who controls the manifest relay (the backend is not trusted by design) can then serve a stale but unexpired signed manifest. The impact is limited by the "newer than installed" selection (no downgrade) and by expiry; it is a freeze/replay window of at most the validity period.

4.3.3. Not run: the full `UpdateManager` install, rollback and launcher flow (covered by 118 passing tests in `device/tests/update`; no end-to-end run against a real release). Unchanged status: Implemented.

### 4.4 Terminal, transfer, watch, channels, crash, config

| # | Area | Result | Evidence |
|---|---|---|---|
| 19 | Terminal gates | Verified on the device: switch off refuses `terminal.open` (frame `terminal.exit`); session ids must match `^trm_[0-9a-f]{16}$` (six bad ids ignored); at most 3 sessions (5 requested, 3 opened, 2 refused); input is re-gated and a switch turned off closes that shell on the next keystroke; `stop_all` leaves 0; oversize and non-string input and out-of-range resize are tolerated. The account-password gate, lockout, idle (15 min) and 8 h limits are backend-side and were not run here | ran `t7_misc.py`; existing `test_terminal.py` (10 tests) |
| 20 | Terminal environment | The shell inherits the agent's whole environment (`dict(os.environ, ...)`), including `PAI_PASSWORD` / `PAI_ENROLL_TOKEN` if the agent was started with them. The owner already has the account, so Low | read `terminal.py` `_open` |
| 21 | Transfer path rules | Verified: destination `../` escape, `/etc/`, a symlinked destination folder and uploads outside the allowed folders, of `~/.ssh/id_rsa`, via `..`, a folder, and with the Files plugin missing are all refused with plain messages; a filename `../../x` is reduced to `x` inside the allowed folder; `clean_name` handles `..`, backslashes, NUL, newline, control characters; a wrong sha is discarded with no leftover `.part`. Note: the refusal text for `/etc/` says "watching files under /etc is not allowed" (wording reused from the watch policy) | ran `t7_misc.py` |
| 22 | Transfer id in the part-file name | `transfer_id` from the frame is interpolated into `.pai-<tid>.part` unvalidated. `../../x` failed with `FileNotFoundError` (the `.pai-..` directory does not exist), so no write escaped; still unvalidated input in a path | ran |
| 23 | Watch spec validation | Interval, path (`..`), pattern count and length, named progress group, failure-context bounds, non-object spec: all refused. `process: {pid: "abc"}` is accepted (then simply never matches) | ran `t6_watch_crash.py` |
| 24 | Watch ReDoS (ISS-0077) | CONFIRMED and wider than reported. `(a|aa)+$` accepted: 0.021 s, 0.141 s, 0.953 s at 24, 28, 32 `a`s (about x7 per 4 characters). `(a|a)*b` is also accepted and is far worse: 2.66 s at 24, 11.17 s at 26 (about x4 per 2 characters, so 40 characters is days). the classic nested-quantifier email-style pattern (`^(([a-z])+.)+...`) is accepted but was cheap on `aaa...!` (0.02 s at 26). `evaluate()` ran 0.38 s on a 30-character hostile log line. It runs in `asyncio.to_thread` and `re` holds the GIL, so the whole agent stalls, not just the watch (measured for the equivalent `files.grep` case: 1.27 s event-loop gap). The backend resends `watch.set` (`src/pai/watch/service.py:468`), so a bad watch survives restart: whether it is resent on every reconnect was not run | ran |
| 25 | Watch/transfer folder rule | System folders (`/etc /proc /sys /root /boot /dev`) and secret dirs (`~/.ssh ...`) are refused first; defaults allow `~`, `/tmp`, `/var/log`, `/mnt`... `~/.pai/state/device_token`, `~/.bash_history` are NOT refused when the Files plugin has no policy | ran: `-> None` |
| 26 | Path policy | Verified: `..`, symlink out, prefix sibling, denied inside allowed, `~`, readOnly for all seven mutating capabilities, list-valued `path`, non-string path. `PATH_PARAMS` (`path, source, destination, outputPath, other, paths`) covers every file parameter of the shipped `files`, `files_server` and `git_server` manifests (grepped); `shell.exec`'s `cwd` and the `url` parameters are not policed by the agent (the shell plugin polices `cwd` itself) | ran `t7_misc.py`; manifest scan |
| 27 | Config store fail-open (device side of ISS-0039) | CONFIRMED. A corrupt `plugin_config/<id>.json` is set aside as `.corrupt`, `load_all()` returns `{}`, `has_policy` is false, and the agent enforces nothing from it (readOnly and deniedPaths gone; allowed roots fall back to the plugin default) until `_sync_plugin_configs` fetches the server copy. It logs an ERROR per plugin and the second sync restores it. Fail-open for a window; intent (documented in the store's docstring) is availability | ran: `loaded = {}, has_policy = False` |
| 28 | Crash report redaction | Weak for env-style names. `PAI_PASSWORD=hunter2`, `DATABASE__PASSWORD=pw`, `SECURITY__JWT_SECRET=...`, `OPENAI_API_KEY=sk-...` are NOT redacted (the `\b(password|...)\b` anchor does not match inside `PAI_PASSWORD`; `_` is a word character), nor `https://user:pw@host`, `{'password': 'x'}` / `{"token": "x"}` (quoted keys), pydantic `input_value='x'`, AWS `AKIA...`, `ghp_...`, private key headers. Redacted: home paths (`/home/x`, `/Users/x`, `C:\Users\x`), JWTs, `pai_enr_` tokens, `bearer`, `password=x`/`api_key: x`, e-mail. Files are 0600; only the newest 5 are kept (ran: 10 written, 5 kept). The server redacts again, with the same weakness per [crash_reports.md](crash_reports.md) | ran `t6_watch_crash.py` |
| 29 | Notifications | `system.notifications.show` calls `notify-send ... title body` without `--`, so a title beginning `-`/`--` is parsed as an option, and the call is a blocking `subprocess.run(timeout=5)` on the event loop thread (read, not run) | read `agent/notifications.py` |
| 30 | Config and credentials | `backend_url` may be `http://` (WS `ws://`) and the login token travels in the WS query string (`transport.py` `connect`): see ISS-0107. `_save_token` writes the token with default permissions and `chmod 0600` after writing, then renames (a short readable window, Low). A password in the YAML only logs a warning if group/other can read the file | read |
| 31 | `sandbox/` | CONFIRMED dead (ISS-0020) and worse than unused: `sandbox_child.py` loads `plugin.py` and `mod.Plugin({})`, which is not the plugin contract (`create_plugin(config)`, `PythonPluginAdapter`), so it could not run any shipped plugin. No `__init__.py`, no importer, `device/README.md` (line 798) already says "There is no sandbox". CLAUDE.md now says "(not imported by anything today)" | ran grep; read |
| 32 | `device/README.md` stale | CONFIRMED: line 55 "Python 3.10+" (package needs >=3.12), line 62 `cd server` | read |

## 5. Test coverage gaps (behaviour with no device test)

Checked by grepping `device/tests` and running the suite; "no test" means no assertion of the behaviour was found.

- `control` frame handling and `control_ack`; idempotency key; invoke timeout; sequential dispatch blocking; sync plugin blocking the loop; `invoke` with a non-hashable capability or non-dict parameters.
- WS close-code handling (4401 re-login, 4003 stop, 4500 backoff) and reconnect backoff: no test mentions them.
- `_sync_once` branches (install, drift reinstall, sha drift, stop, uninstall, report): only the lock test (`test_plugin_changes_are_serialized.py`).
- Plugin id / version validation and path escape; manifest id equals frame id; failed upgrade rollback; `_install_plugin` checksum branches (only `test_transport_plugins.py`, `test_plugin_packages.py` unpack tests, no missing-checksum test); `.deps-installed` stamp with pip failure is tested (`test_plugin_post_install.py`).
- Watch: ReDoS, hostile line cost, per-pattern runtime bound; `(a|a)*b`.
- Crash redaction cases for env-style, URL, quoted-dict secrets (the tests assert only what is redacted).
- Transfer id validation; Files-plugin-missing is tested; `unique_target` race.
- Terminal: environment scrubbing, idle and age limits are backend-side (not in device tests).
- The `pai_device` isolation rule (no AST/grep test, ISS-0026) and `sandbox/` removal.
- Plugin adapters: native ABI errors (`pai_plugin_invoke` rc != 0, free), `ctypes` load failure.
- `notify-send` option handling.

## 6. Recommended fixes (ordered)

1. Validate `plugin_id` (`^[a-z0-9][a-z0-9_-]*$`) and `version` (PEP 440 or semver) in `DevicePluginManager.install/uninstall` and in `_handle_install/_uninstall`; require `manifest["id"] == plugin_id`; use `plugin.dir` removal rather than `plugin.dir.parent` unless it is an id folder under the root.
2. Make install transactional: keep the old version until the new one starts; on a start failure restart the old one and report `failed`.
3. Dispatch invokes as tasks (bounded concurrency, per-request `asyncio.wait_for` using the capability's `timeoutSeconds`), implement `control` cancel with `control_ack` (`operation`, `status` keys), and add a bounded recent-`idempotency_key` cache that replays the stored result.
4. Run synchronous plugin `invoke` through `asyncio.to_thread`.
5. Refuse a missing/empty checksum at install; replace `print` with the logger.
6. Replace `re` for user patterns (watch, `files.grep regex`, channel redaction) with a timeout-capable engine or run the match in a killable subprocess with a time budget; at minimum reject alternation inside a repeated group and measure.
7. Crash redaction: use the channel `Redactor` rules (`[A-Za-z0-9_.-]*KEYWORDS` prefix, quoted keys, URL credentials, key blocks) in `crash.py`; share one implementation.
8. Delete `sandbox/`; add an AST test for the isolation rule; refresh `device/README.md`.
9. Either use `CLOCK_SKEW_SECONDS` in `verify_manifest` or delete it and the comment.

## 7. Implementation Status and Verification

Verified (ran): sections 4.1 rows 2, 4, 5, 7, 8, 9; 4.2 rows 11, 12, 13, 15; 4.3 table; 4.4 rows 19, 21, 23, 24, 26, 27, 28. Read only: rows 1, 3, 6, 14, 16-18, 29, 30. Not run: real backend, real downloads, Android, the account-password gate and the terminal idle/age limits.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial deep audit | Second-pass audit of the design docs system |
| 2026-12-22 | 1.1 | `DevicePluginManager.install` rolls a failed upgrade back to the previous version | ISS-0158 |

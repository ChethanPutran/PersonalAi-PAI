# Watchers (long-running job monitoring)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-AGT-004 |
| Title | `watch.*`: device-side checks, server-side state machine, notifications, opt-in failure context |
| Module | [11 Agents and automation](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (tests run 2026-12-11, section 6); one device-side ReDoS defect found |
| Owner | Watchers |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [agent_tools_and_safety.md](agent_tools_and_safety.md) (watch is not an agent tool), `src/pai/watch/README.md` (linked, not copied), [remote_access_switches.md](../03_device_management/remote_access_switches.md), [device_agent_package.md](../03_device_management/device_agent_package.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/watch/` (`models.py`, `service.py`, `plugin.py`, `handlers.py`, `store.py`, `notifier.py`), `device/src/pai_device/watch/` (`checks.py`, `runner.py`, `policy.py`, `context.py`), `src/pai/api/routes/watches.py`, `device/src/pai_device/agent/agent.py:154,485`, table `watches` |

## 2. Problem Statement

"Tell me when my training finishes or crashes" must work without an LLM running while nothing happens and without the server polling the device.

## 3. Current Implementation

### 3.1 Spec and capabilities

- `WatchSpec` (`watch/models.py`, mirrored by `validate_spec` on the device): a `process` target (pid, program name and/or command-line fragment, matched on the device) and/or a `log` target (absolute path without `..`, `done_patterns`,
  `error_patterns` defaulting to Traceback, CUDA OOM, RuntimeError..., a `progress_pattern` with named groups, `stall_seconds`), `interval_seconds` 5 to 3600 (default 30), `notify_stall`, `expires_after_hours` (default 72, max 720),
  opt-in `context_on_failure` + `context_lines` (default 20, max 50). Limits: 10 patterns, 200 characters each, a heuristic against nested quantifiers.
- Capabilities (builtin family `watch`, not user-switched): `watch.create`, `watch.status`, `watch.list`, `watch.stop`. `watch.create` resolves a device by id, name or the request's source device, builds the spec (it deliberately has no
  failure-context parameter) and calls `WatchService.create`, which first applies `remote_access_denial(kind="invoke")` for a device other than the caller's, limits a user to **20 active watches**, saves, and sends `{"type": "watch.set", "watches": [...]}` to the device.
  It is **not** behind an approval prompt (the package README says so).

### 3.2 Device (`pai_device/watch`)

`WatchRunner` runs one asyncio task per watch; each check runs `evaluate` in a thread: process lookup through `/proc` (`ProcessLister`), log tail (reads at most 64 KB / 5000 lines, only lines written after the watch started count as matches), conditions
`ok | stalled | finished | error | not_found`. Paths follow `watch/policy.py` (Files plugin folder rules when the user set them; otherwise home, `/tmp`, `/var/log`, `/mnt`, `/media`, `/srv`, `/data`, `/workspace`; never `/etc`, `/proc`, `/sys`, `/root`, `/boot`, `/dev`, `~/.ssh`, `~/.aws` and similar).
A spec the device refuses is reported back as an error report. Terminal conditions are re-sent every interval until the server removes the watch, so a report lost while offline still arrives. `capture_failure_context` (`context.py`) reads the last lines, redacts them with the channel redactor
(fail closed if a redaction pattern is bad), caps 4 KiB per line and 16 KiB, and returns `{"lines": ...}` or `{"note": why not}`.

### 3.3 Server (`WatchService`)

- `apply_report` is a pure function: keeps a bounded `clean_sample`, tracks pace for an ETA (`PACE_KEYS`), and turns `finished`/`error` into terminal status plus a push, `ok -> stalled` into one push, recovery into a quiet event; reports for a watch that already ended are ignored.
  Only the device a watch runs on may report on it (`on_report`).
- `sweep` (every 30 s): device silent for more than `max(180 s, 3 x interval)` -> `device_offline` + one "lost" push; past `expires_at` -> `expired` + push; failure-context lines deleted after `watch.failure_context_retention_hours` (default 48); finished watches deleted after 30 days.
- State is in the `watches` table and reloaded at start; `sync_device` re-sends the full list on every create/stop and when a device reconnects. One lifecycle trace per watch (never the process name or log path).
- Failure context is stored in the watch's `flags`, never put in the view, summary, notification or capability result; only `GET /watches/{id}/failure-context` (owner) returns it. `PUT /watches/{id}/failure-context` is the owner's switch.

## 4. CLAUDE.md and README Claims Checked

| Claim | Result | Evidence |
|---|---|---|
| The device checks locally; no LLM runs while nothing happens | Confirmed | `watch/runner.py`; the server only handles reports |
| Remote creation needs the device's remote-use switch | Confirmed | `service.py` `create` calls `remote_access_denial(... kind="invoke")` |
| `watch.*` is never an agent tool | Confirmed (`agent/tools.py:21`); untested | see [agent_tools_and_safety.md](agent_tools_and_safety.md) |
| Failure context never reaches a model | Confirmed by construction and a test that sweeps every view and capability result (`tests/watch/test_failure_context.py:58-60`) | test run |
| "Device re-validates specs and applies the Files folder rules" | Confirmed | `runner.py` `set_watches`, `policy.py` |
| README says tests include `device/tests/test_watch_context.py` and `tests/server/test_watch_failure_context_api.py` | Confirmed; both passed (with `tests/consent/test_builtin_confirmation.py`: 20 passed) | run below |

## 5. Known Limitations and Findings

- **ReDoS on the device (confirmed by running the heuristic).** The "no nested quantifiers" check (`_CATASTROPHIC` in `watch/models.py` and `device/.../watch/checks.py:19`) does not catch alternation inside a repeat. `check_pattern(r"(a|aa)+$")` is accepted (while `(a+)+$` and `(.*a){20}` are rejected), and that pattern takes 0.04 s, 0.23 s and 1.58 s on 24, 28 and 32 `a` characters followed by `b` in CPython's `re`; time grows exponentially.
  Patterns come from the planner (`watch.create` has no approval) and are matched against log lines the monitored job writes (up to 64 KB per check) in `asyncio.to_thread`, which cannot be cancelled. A pattern like this therefore pins a device thread and, repeated every interval, the agent's CPU. Suggested fix: run patterns with the `re2`/`regex` timeout or a line-length and time cap, or whitelist a pattern grammar.
- `trusted_output=("watch.",)` marks every `watch.*` result as the user's own data for taint tracking (`watch/plugin.py`, `planning/taint.py`), but `watch.status` carries log-derived text (`matched` up to 300 characters, `progress` values, `detail`). A line written by an attacker into a log the user watches can reach the planner and the reply model unmarked. Needs verification of what the downstream guard does with it; the package README acknowledges the line leaves the device.
- Only `pai-device` (Linux/server) runs watches; Android and the Flutter-on-Linux app do not.
- `watch.create` runs no approval prompt; a goal containing injected text could ask to watch any file the folder rules allow and then read matched lines through `watch.status`.
- No test asserts the agent denial of `watch.`, `transfer.`, `channel.` prefixes.

## 6. Tests

`.venv/bin/python -m pytest tests/agent tests/watch device/tests/test_watch.py tests/prompts/test_agent_react_prompt.py -q -p no:cacheprovider`: **204 passed in 11.48 s** (`tests/watch`: 51 test functions across `test_watch_service.py` 32, `test_failure_context.py` 10, `test_watch_contract.py` 6, `test_resolve_device.py` 3; `device/tests/test_watch.py`: 19).
`.venv/bin/python -m pytest device/tests/test_watch_context.py tests/server/test_watch_failure_context_api.py tests/consent/test_builtin_confirmation.py -q -p no:cacheprovider`: **20 passed**. No real training job, push service or Android device was involved.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
| 2026-12-22 | 1.1 | `watch` no longer declares `trusted_output`: every `watch.*` result is untrusted for `$ref` taint (ISS-0081). Test `tests/watch/test_watch_output_untrusted.py` | A sample holds log-derived text (`matched`, `progress`, `detail`) |

## 8. Deep audit 2026-12-11

ISS-0077 CONFIRMED and larger than reported: `(a|a?)+$` is accepted and took 11.05 s on 24 characters; inside `asyncio.to_thread` the whole event loop stalled 11.63 s (the GIL is held), so one hostile pattern or log line freezes every watch and the heartbeat of the device agent. ISS-0081 CONFIRMED by reading (`trusted_output=("watch.",)` with log-derived fields kept by `clean_sample`). Details: [agent_loop_bounds_audit.md](agent_loop_bounds_audit.md) section 7. Status: Verified, with a High device-side defect.

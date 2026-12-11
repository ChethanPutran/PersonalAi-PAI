# Remote Access Rule

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-007 |
| Title | Per-device remote access (`remote_access_denial`) |
| Module | [08 Security](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_pipeline.md](authorization_pipeline.md), [authentication_and_tokens.md](authentication_and_tokens.md), [../03_device_management/remote_execution.md](../03_device_management/remote_execution.md), [../03_device_management/README.md](../03_device_management/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/remote_access.py`, callers: `security/manager.py:275-282`, `src/pai/api/routes/plugins.py:61-77`, `documents/service.py:37`, `watch/service.py:403`, `channels/service.py:162-171` |

## 2. Problem Statement

A user with several devices should not have one compromised or confused client (the web page, an agent, a schedule, another phone) silently install or
run plugins on a device that never agreed to it.

## 3. Goals and Non-Goals

### Goals
- One function answers "may this request act on that device" for every path.
- Off by default; fail closed; never reveal another user's device.

### Non-Goals
- The device-side re-check and the switches' storage and UI (module 03).
- Terminal access, which has its own `allow_terminal` switch and password gate (not this rule).

## 4. Current Implementation

`remote_access_denial(device_manager, user_id, target_device_id, source_device_id, kind)` (`remote_access.py:33-63`), `kind` is `install` or `invoke`:

1. Target device missing, or its `user_id` differs: `device_not_found` "Device not found." (same answer for both, 43-46).
2. `source_device_id` equals the target: local, allowed (48-49).
3. Otherwise `allow_remote_install` (install) or `allow_remote_invoke` (invoke) must be true; absent attribute counts as false. Messages name the device and the app setting to change.

Callers:
- `SecurityManager.authorize` runs it with `kind="invoke"` for every plugin run (chat plans, schedules, agents, tester), after the plugin-enabled check (`manager.py:275-282`).
  A denial is audited as an authorization deny.
- Plugin routes (`_authorize_remote`, `routes/plugins.py:61-77`) use `kind="install"`, write `REMOTE_INSTALL_DENIED`, and answer 404 for not found, 403 otherwise.
- Documents, watch creation and live channels (`documents/service.py`, `watch/service.py`, `channels/service.py`) call the same function.

Where `source_device_id` comes from: the `X-PAI-Device-Id` header, or the device token's own device for a device credential
(`get_source_device_id`, API module, per CLAUDE.md; not read for this document). A missing source counts as remote (`tests/plugins/test_remote_access.py::test_no_source_device_counts_as_remote`).

### Limitations and known issues
- The "local" exemption trusts the header for login tokens. A client that lies about its source device gets local treatment only for a device the same user owns, so it
  gains nothing across users; within one user it bypasses the remote switch (test 61 shows another user's device stays "not found" when spoofed local). The owner's own other client can therefore choose to claim local; the switch protects against agents, schedules and the web, not against the owner's own authenticated client.
- `authorize` skips the check when `device_manager` is `None` (`manager.py:276`); the manager refuses to initialise without one (180).
- Built-in plugins skip it by design (`is_builtin_plugin`; CLAUDE.md).

## 5. Proposed Design

None.

## 6. Design Alternatives

Server-signed source device claims (so the header cannot be asserted) were not implemented; the device-scoped JWT does bind the source for managed containers.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Single rule function | Done | `remote_access.py` |
| 2 | Apply to invoke, install, documents, watch, channels | Done | callers above |
| 3 | Bind login-token source device server-side | Not started | none |

## 8. Implementation Status

Implemented, Verified: `tests/plugins/test_remote_access.py` (6 tests), run 2026-12-11 together with `tests/chat/test_chat_streaming.py` and `tests/planning/test_task_taint.py`: 33 passed.

## 9. Testing and Validation

Acceptance: off by default; each switch independent; a device acting on itself always allowed; no source means remote; someone else's device is not found; the message says how to fix it. All asserted.

## 10. Known Limitations and Future Work

See section 4. Update this document if the source header is ever bound to a token.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## 12. References

`CLAUDE.md` "Remote access is per device and off by default".

## Deep audit 2026-12-11

**Finding F-SEC-A2 (High, Verified):** the rule's notion of "from the device itself" is the `X-PAI-Device-Id` header (or the `device_id` in the chat body) when the caller
holds a LOGIN token. Run: `POST /plugins/camera_linux/install` for the user's own device returned 403 `remote_install_disabled` without the header and 409 (authorization
passed, device offline) with `X-PAI-Device-Id: <that device>`. The ownership part of the rule holds (someone else's device is 404 in every path tried), but the opt-in switch only
protects against callers that cannot choose their header: device-scoped tokens (the token names the device, `dependencies.py:74-75`). Anyone with the user's login token (web session,
a stolen phone, an agent that can send HTTP) can switch themselves into "local". Step 3 of the plan (bind the login-token source device server-side) is the fix; until then
the switch should be described as a guard between a user's devices, not against a stolen login token. Evidence: [authorization_matrix_results.md](authorization_matrix_results.md) 5.5, 6 (F-SEC-A2).
Implementation status remains Implemented for the documented rule; the stronger security claim is not met.

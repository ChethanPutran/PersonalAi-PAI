# Prompt and Plugin Guards

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-006 |
| Title | `PromptGuard`, `StreamingSanitizer` and `PluginGuard` |
| Module | [08 Security](README.md) |
| Status | Approved (as built); `PluginGuard` Deprecated in practice |
| Implementation status | `PromptGuard` and `StreamingSanitizer`: Implemented. `PluginGuard`: Not wired (dead code) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [taint_and_untrusted_data.md](taint_and_untrusted_data.md), [../10_llm_and_voice/README.md](../10_llm_and_voice/README.md), [../05_memory_and_context/README.md](../05_memory_and_context/README.md) (the memory guard reuses these patterns) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/guards/llm_guard.py`, `guards/stream_guard.py`, `guards/plugin_guard.py`, `src/pai/config/models/prompts.py`, `src/pai/app_context.py:299`, `src/pai/api/routes/devices.py:577-599` |

## 2. Problem Statement

Text from memory, history, tools, files and the user is untrusted and can imitate the prompt's structure. Model output can leak keys or tool
syntax. Both need a mechanical filter independent of the model.

## 3. Goals and Non-Goals

### Goals
- Stop user or tool content closing its own envelope.
- Flag known injection phrasings.
- Redact secrets and strip tool-call text from replies, also while streaming.

### Non-Goals
- Preventing injection by pattern matching alone. The real boundary is that model text cannot choose capabilities, parameters of risky actions, or approvals (PAI-SEC-001, PAI-SEC-009).
- Memory-write guarding (`memory/safety`, module 05); it only imports the pattern lists (`llm_guard.py:515-524`).

## 4. Current Implementation

### `PromptGuard` (`llm_guard.py`)
Config `PromptsGuardConfig` (`config/models/prompts.py:18-25`): `request_mode` default `warn`, `response_mode` default `sanitize`; enum `off | warn | sanitize | reject`.

- `inspect_request` (264-343): mode `off` returns inputs unchanged. Otherwise (modes warn, sanitize, reject behave the same until the last step)
  it escapes boundary tokens (`<<<BEGIN_...>>>`, case and spacing variants, regex at 56-59) in `user_text`, memory, history, tool results and
  attachments, then runs 8 injection patterns (override, role change, role injection, prompt extraction, jailbreak keyword, role-play, XML role tag,
  "new instructions"). Findings set `safe=False`, are logged and written to the span as tags only. It does NOT remove matched text. Only `reject` raises `PromptInjectionDetected`.
- `sanitize_response` (349-453): unless `off`: strips tool-call envelopes (4 patterns), redacts 13 secret shapes (OpenAI/Anthropic/GitHub/Slack/Google/AWS keys,
  PEM private keys, JWTs, bearer tokens, Postgres/Mongo URLs with passwords) to `[REDACTED:<tag>]`, flags jailbreak-success phrases (informational), and uses
  `fallback_reply` if nothing is left. `reject` raises `SensitiveOutputDetected` after the redaction.
- Difference between `warn` and `sanitize` is not implemented: for requests both only escape and flag; for responses `warn` (anything not `off`/`reject`) already sanitizes.
  CLAUDE.md's "off | warn | sanitize | reject" lists four modes; code has three behaviours.

### `StreamingSanitizer` (`stream_guard.py`)
Incremental version for streamed text and voice: releases at word boundaries, holds lines that may become tool envelopes or PEM/fenced blocks (max 8000 chars held),
applies the same pattern sets, counts stats, tracks jailbreak markers across pieces. It honours `off`; it does not raise in `reject` mode (it only sanitizes), unlike `sanitize_response`.
CLAUDE.md requires it for every streamed reply; the call sites are in the chat and voice modules (tests: `tests/chat/test_chat_streaming.py`, `tests/security/test_tag_tool_calls.py`).

### `PluginGuard` (`plugin_guard.py`)
Designed as a pre-invoke guard: capability in catalog, trusted source device (`requires_trusted_source`), `shell.exec` prefix whitelist
(`_command_allowed`, rejects `; & | < > $ \` newline`), file path roots (`_path_in_roots`, rejects `..`, resolves symlinks), confirmation gate, and a `PluginAuditModel` row per decision.

Reality (checked 2026-12-11):
- `check()` has no caller in `src/pai`; the guard is constructed (`app_context.py:299`) and stored on the orchestrator, and only `trust_device` / `untrust_device` are used,
  by `POST/DELETE /devices/{id}/trust` (`api/routes/devices.py:577-599`).
- `check()` calls `plugin_manager.lookup_capability(...)`; no such method exists in `src/pai`, so calling it would raise `AttributeError`.
- The `TrustedDeviceModel` table is therefore written but never read for a decision. `metadata.requires_trusted_source` is read nowhere else.
- The real enforcement it describes is elsewhere: plan-time shell prefix check (`planning/goal_decomposer.py:889-890`), manifest/device settings in the authorization pipeline (PAI-SEC-005),
  and the device plugin's own checks (module 03).

### Limitations and known issues
- Injection patterns are English-only regular expressions; a determined attacker bypasses them. Treat them as telemetry, not a gate.
- `_escape_boundaries` only replaces tokens shaped like `<<<BEGIN|END_...>>>`; a block that uses a different delimiter is not protected.
- Tool-call stripping (`function_call_syntax`) removes any whole line shaped `a.b(...)`, which can delete legitimate code lines from a reply.
- `untrust_device` does not check device ownership but only deletes the caller's own row (`plugin_guard.py:89-100`), so it is harmless.

## 5. Proposed Design

None. Recommendation: either wire `PluginGuard.check` (and add `lookup_capability`) or delete the class, the `/trust` routes' meaning, and the two tables' use; ship one decision with an ADR.

## 6. Design Alternatives

Keeping defense-in-depth on the server for shell and file paths (what `PluginGuard` tried) versus trusting the device and the pipeline; the pipeline plus device check is what runs.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | `PromptGuard` request and response stages | Done | `llm_guard.py` |
| 2 | `StreamingSanitizer` | Done | `stream_guard.py` |
| 3 | Make `warn` and `sanitize` differ, or collapse them | Not started | `llm_guard.py:274-343` |
| 4 | Wire or remove `PluginGuard` | Not started | `plugin_guard.py` |

## 8. Implementation Status

`PromptGuard`: Implemented, Verified (`tests/security/test_llm_guard.py` 6 tests, `test_tag_tool_calls.py` 3; 153 passed). `StreamingSanitizer`: Implemented; its
tests are in `tests/chat` and `tests/security/test_tag_tool_calls.py` (the chat file was not run). `PluginGuard`: no test references it (searched `tests/`); Not wired.

## 9. Testing and Validation

Add a test that `request_mode=warn` leaves text unchanged except boundary tokens, and a streaming test for `reject` mode.

## 10. Known Limitations and Future Work

See section 4.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-22 | 1.1 | `PluginGuard.check` and its helpers deleted (ISS-0009); only the trusted-device store used by `/devices/{id}/trust` remains. Test `tests/security/test_plugin_guard_trust.py` | Dead and broken (`lookup_capability` exists nowhere); every rule it held is enforced on the live path (`SecurityManager.authorize`, the device) |
| 2027-01-02 | 1.2 | `SECRET_PATTERNS` catches keys with a named prefix (`sk-proj-` and the like), in memory, replies, streams and the skill check (ISS-0563). Test `tests/security/test_secret_patterns.py` | Such a key passed every reader of the list |

## 12. References

`CLAUDE.md` "PromptGuard", "Voice and streaming", "Security Notes".

## Deep audit 2026-12-11

- **ISS-0009 FIXED 2026-12-22: `PluginGuard.check` deleted (the least risky option: a second copy of rules the live path already enforces could only conflict); the trusted-device table stays and still gates nothing.** Original finding: **CONFIRMED.** `grep -rn "plugin_guard\|PluginGuard" src` finds only the construction (`app_context.py:299`), the orchestrator attribute (`orchestrator.py:169`) and the two `/devices/{id}/trust` routes; `PluginGuard.check` has no caller and calls `plugin_manager.lookup_capability` (`plugin_guard.py:122`), which exists nowhere. The trust list gates nothing. Also, `DELETE /devices/{id}/trust` has no ownership check but is keyed by the caller's own `user_id`, so it cannot touch another user's trust rows (not a vulnerability).
- **ISS-0013 CONFIRMED by reading.** `inspect_request` (`llm_guard.py:274-343`) performs the same steps in `warn` and `sanitize` (escape boundaries, flag injection patterns, log a warning; nothing is removed); only `reject` raises. `StreamingSanitizer` reads the mode only for `off` (`stream_guard.py:49-50`); it never raises in `reject`. Config default: `request_mode: warn`, `response_mode: sanitize` (`config.yaml:433-434`).

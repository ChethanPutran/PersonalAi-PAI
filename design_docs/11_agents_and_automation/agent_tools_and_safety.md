# Agent Tools and Safety

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-AGT-002 |
| Title | What an agent may call, how calls are authorized, and the prompt-injection defences |
| Module | [11 Agents and automation](README.md) |
| Status | Approved (as built); one confirmation gap found (section 5) |
| Implementation status | Partially Implemented (the stated safety model is implemented and tested; built-in "ask first" capabilities are not gated on the agent path, needs verification) |
| Owner | Agents (authorization semantics belong to security) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [react_agent_runtime.md](react_agent_runtime.md), [watchers.md](watchers.md), [capability_routing.md](../01_orchestration/capability_routing.md), [vision_image_describe.md](../10_llm_and_voice/vision_image_describe.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/agent/tools.py`, `sources.py`, `loop.py`, `protocol.py`, `src/pai/orchestration/orchestrator.py:1296-1470` (`execute_action`), `src/pai/tasks/manager.py:141,505,697`, `src/pai/app_context.py:476-477` |

## 2. Problem Statement

An agent acts alone for minutes on the user's devices and reads untrusted content (web pages, files, screens). It must never hold power the user does not have, never start agents or send
replies as actions, and never take orders from what it reads.

## 3. Current Implementation

- **Tool set.** The agent gets only the capability ids named in `spec.tools` (exact names or globs) intersected with the user's live capabilities at spawn time. `DENY_PREFIXES = ("agent.", "chat.", "watch.", "transfer.", "channel.")` (`tools.py:21`):
  never granted even by a glob, an exact name is rejected with a message, `suggest_tools` and `available_tools` exclude them too. The loop can only call a name found in its own `ToolRegistry`; unknown names come back as an error listing valid tools.
  Control tools `say`, `ask_user`, `finish` cannot be shadowed (`ToolRegistry.add` raises).
- **Execution path.** Every call is `CapabilityTool.run -> OrchestratorCapabilitySource.execute -> orchestrator.execute_action(... request_id=call_id, agent_id=...)`: resolve capability, select device, authorize through
  `SecurityManager.authorize` for plugin capabilities with `origin = context.origin or AGENT_AUTONOMOUS` (`orchestrator.py:1411-1427`), create the task, submit and wait. The call id is unique per call
  (`<agent>:<step>:<random>`) because `execute_action` de-duplicates identical `(request, capability, params)`. A `PermissionError` comes back as `DENIED ... do not retry`. Arguments are validated against the capability's JSON schema first.
- **Prompt-injection defences.** Tool output is size-bounded (`observation_max_chars`), passed through `PromptGuard.inspect_request` (`guard_filters`), wrapped between boundary markers the prompt declares to be DATA, with `<<<` neutralised inside it. The goal, agent name and
  user messages are boundary-escaped too. What the agent says (`thought`, `say`, `ask_user`, `finish`) goes through `PromptGuard.sanitize_response`, and empty text is skipped because the guard would answer an empty string with a canned reply. Only the goal and `USER MESSAGE` lines are instructions (prompt `agent.react` v1.2.0).
- **Screens as tool data.** `computer.observe` is rendered by `format_observation` into a compact element list, never raw JSON or base64 ([computer_control_contract.md](computer_control_contract.md)).

## 4. CLAUDE.md Claims Checked

| Claim | Result | Evidence |
|---|---|---|
| An agent's tools run only through `orchestrator.execute_action` | Confirmed | `agent/sources.py:41-47` is the only call into the orchestrator; `agent/tools.py` `CapabilityTool.run` is the only tool class; `grep` finds no other `capability_router`/executor call in `src/pai/agent/` except `describe_capabilities_with_schema` (read-only, `sources.py:32`) |
| Unique request id per call | Confirmed | `loop.py` `_call_tool` (`call_id=f"{run.id}:{step}:{uuid...}"`); `ToolContext.call_id` (`tools.py:53`) |
| Agents can never be granted `agent.*` / `chat.*` | Confirmed | `tools.py:21`, `resolve_tool_patterns` (`tools.py:147`); tests: `tests/agent/test_protocol_and_tools.py::test_agent_and_chat_capabilities_are_never_granted`, `test_runtime.py:276` |
| `watch.*` is never an agent tool | Confirmed in code (`tools.py:21`, comment "a watch outlives the run that made it"); **no test** names `watch.`, `transfer.` or `channel.` (the existing tests use only agent/chat names) | grep of `tests/agent`, `tests/watch` |
| Tool output is untrusted data: guarded, bounded, boundary-wrapped; never in the instruction part | Confirmed for successful output; see 5 for error text | `loop.py` `_call_tool`, `protocol.wrap_observation` |
| Never send empty text to `sanitize_response` | Confirmed | `loop.py` (thought guarded by `.strip()`), runtime README |
| Agents run autonomously: sensitive actions need on-screen approval | Confirmed for plugin capabilities (`Origin.AGENT_AUTONOMOUS` -> `OriginPolicy` APPROVAL_REQUIRED for sensitive actions, `security/policies/builtin/origin_policy.py:21`); not for built-ins, see 5 | code reading |

## 5. Known Limitations and Findings

- **Built-in capabilities that ask first are not gated for agents (needs verification at runtime).** Built-ins skip `SecurityManager.authorize` by design (`orchestrator.py:1399-1403`). Their approval comes from `TaskManager.confirming_builtins`, which is
  applied only inside `create_initialized` (`tasks/manager.py:697`, the planner path). `execute_action` calls `create_task` directly with a fresh `TaskSpec` and never consults `confirming_builtins` (`orchestrator.py:1372-1425`, `tasks/manager.py:141-195`).
  An agent granted `image.describe`, `document.generate_image|audio|video`, `document.ocr` (vision engine), web-page readers or note tools (all declared ask-first, filled into `confirming_builtins` at `app_context.py:476-477`) would therefore run them without the dialog.
  No test covers `execute_action` with a confirming built-in (`tests/consent/test_builtin_confirmation.py` has no agent or `execute_action` case).
- `DENY_PREFIXES` is a prefix list: a new family that must stay out of agents (for example one that moves money) is allowed until someone adds it.
- Tool failure text is escaped but not filtered or wrapped (see [react_agent_runtime.md](react_agent_runtime.md) section 5).
- `agent.start` has no confirmation of its own, so a planner that reads injected content could start an agent; the agent is still limited to the tools it is given and to the user's own approvals for plugin actions.

## 6. Tests

`tests/agent/test_protocol_and_tools.py` (13), `test_runtime.py` (22), `test_loop.py` (24: denial feedback, boundaries, empty-text handling), `test_agent_builtin_plugin.py`, `test_wiring.py`; run result in [react_agent_runtime.md](react_agent_runtime.md) section 4 (204 passed).

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
| 2026-12-22 | 1.1 | `AgentLoop._failed` filters tool/service error text (`detail`), flattens it to one line and wraps it in the tool-result boundary; only the agent's own wording stays outside (ISS-0085). Test `tests/agent/test_loop.py::test_tool_error_text_is_wrapped_and_cannot_forge_a_user_message`. Stored args (30 days) are not redacted yet | Error text could forge the live-user-message line |
| 2026-12-22 | 1.2 | Tests for the `watch.`/`transfer.`/`channel.` denial (`tests/agent/test_protocol_and_tools.py`); the `Origin.VOICE` approval rule is covered by `tests/voice/test_approval_prompt.py` | ISS-0086 |

## 8. Deep audit 2026-12-11

Full results: [agent_loop_bounds_audit.md](agent_loop_bounds_audit.md) (PAI-AGT-007).

- ISS-0078 CONFIRMED by reading: `confirming_builtins` is consulted only at `tasks/manager.py:697` (planner path); `execute_action` (`orchestrator.py:1296-1470`) neither authorizes built-ins nor applies the gate. Reproduction is with another auditor.
- ISS-0085 CONFIRMED and raised to Medium: tool error text is un-wrapped and unfiltered, and can forge the `USER MESSAGE (live, from the user — follow it)` line (ran with the real `PromptGuard` filters installed).
- ISS-0086 closed 2026-12-22: both are now tested (see the history row).
- New: a denied tool can be retried each step (10 of 10 steps executed); `UsageLimitExceeded` is swallowed by the loop so `usage_limit_reached` is unreachable for model calls.
- Implementation status: Partially Implemented (unchanged), with the ISS-0078 half upgraded from "needs verification" to "confirmed by reading".

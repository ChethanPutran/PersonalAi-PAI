# 11 Agents and automation

| Field | Value |
|---|---|
| Document ID | PAI-AGT-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `.venv/bin/python -m pytest tests/agent tests/watch device/tests/test_watch.py tests/prompts/test_agent_react_prompt.py -q -p no:cacheprovider`: **204 passed in 11.48 s**; `device/tests/test_watch_context.py tests/server/test_watch_failure_context_api.py tests/consent/test_builtin_confirmation.py`: **20 passed**) |

## Responsibilities

Runs long-lived ReAct agents that work toward a goal with the user's own capabilities and can be talked to (built-in `agent` plugin, `POST /agents`), defines how an agent sees and drives a screen
(computer-control contract), and watches long-running jobs on a device without a model in the loop (`watch.*`). It also records the status of the older `pai/agents` stubs.

It does **not** decide authorization or confirmation (security module: the agent only runs under `Origin.AGENT_AUTONOMOUS`), implement the device plugins that perform `computer.*` actions (plugin system), or push notifications (notifications).

## Packages

| Package / file | Role |
|---|---|
| `src/pai/agent/` (+ `README.md`, `COMPUTER_CONTROL.md`) | `AgentRuntime`, `ReactLoop`, `AgentRun`, tools, events, store, built-ins, observation formatter |
| `src/pai/agents/` | older `BaseAgent` / `AgentManager` stubs (idle) |
| `src/pai/watch/` (+ `README.md`) | `WatchService`, spec models, built-ins, store, push notifier |
| `device/src/pai_device/watch/` | device-side `WatchRunner`, checks, folder policy, failure-context capture |
| `src/pai/api/routes/agents.py`, `watches.py` | REST, SSE and WebSocket surface |
| `prompts/agent/react/` | agent system prompt (current v1.3.0) |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [react_agent_runtime.md](react_agent_runtime.md) | PAI-AGT-001 | Spawn, loop, budgets, events, persistence, API | Approved (as built) | Verified |
| [agent_tools_and_safety.md](agent_tools_and_safety.md) | PAI-AGT-002 | Tool allow-list, execution path, injection defences, claims checked | Approved (as built) | Partially Implemented (ask-first built-ins not gated on the agent path, needs verification) |
| [computer_control_contract.md](computer_control_contract.md) | PAI-AGT-003 | Link to the contract, screen formatter, prompt rules | Approved (as built) | Partially Implemented (screenshot fallback not built; device plugins not audited) |
| [watchers.md](watchers.md) | PAI-AGT-004 | `watch.*`, device runner, state machine, failure context | Approved (as built) | Verified (one device-side ReDoS defect) |
| [legacy_agents.md](legacy_agents.md) | PAI-AGT-005 | `pai/agents` stubs | Deprecated (de facto) | Stubs, unused, untested |
| [routines_handoff_integrations_plan.md](routines_handoff_integrations_plan.md) | PAI-AGT-006 | Routines, handoff, integrations, intelligence plan (moved from `docs/`) | Proposed | Not audited |
| [agent_loop_bounds_audit.md](agent_loop_bounds_audit.md) | PAI-AGT-007 | Loop bounds, denied-tool retries, tool-output injection, usage limit in agents, watcher ReDoS | Approved (audit record) | Verified with scripted LLM; ReDoS (High) open |
| [suggestions.md](suggestions.md) | PAI-AGT-008 | PAI acts first: offers after an event, later event rules the user approved in advance | Draft | Not started |

## Related ADRs

None for this module yet. Candidates: delete `pai/agents`; whether built-in ask-first capabilities must be gated when an agent calls them; allow agents to start sub-agents (`DENY_PREFIXES` says "not yet").

## CLAUDE.md claims checked

| Claim | Result | Evidence |
|---|---|---|
| An agent's tools run only through `orchestrator.execute_action` | Confirmed | `agent/sources.py:41-47`; no other orchestrator call in `src/pai/agent/` |
| Unique request id per call (execute_action de-duplicates per request id) | Confirmed | `agent/loop.py` `_call_tool`; `orchestrator.py:1324-1339` |
| Agents can never be granted `agent.*` / `chat.*` | Confirmed | `agent/tools.py:21,147`; test `test_protocol_and_tools.py::test_agent_and_chat_capabilities_are_never_granted` |
| `watch.*` is never an agent tool | Confirmed in code (`tools.py:21`); no test | [PAI-AGT-002](agent_tools_and_safety.md) |
| Agent plugin is built in, off until enabled, `POST /agents` returns 403 `agent_plugin_disabled`, capabilities `requires_user_enable` | Confirmed | `api/routes/agents.py:67-70`, `agent/plugin.py` PLUGIN, `agent/handlers.py`, `tests/agent/test_agent_builtin_plugin.py` |
| Agents use `Origin.AGENT_AUTONOMOUS` (sensitive actions need on-screen approval) | Confirmed for plugin capabilities; **built-in ask-first capabilities skip the gate on this path** (needs verification) | `orchestrator.py:1399-1427`, `tasks/manager.py:697` |
| Prompt `prompts/agent/react` v1.1.0 carries the COMPUTER CONTROL rules | Stale: current is v1.3.0 | `prompts/agent/react/_meta.yaml` |
| `agents/` are older stubs | Confirmed: initialized, never started, never called | [PAI-AGT-005](legacy_agents.md) |
| Watch: device checks locally, remote creation needs the remote-use switch, failure context is opt-in and never reaches a model, 48 h retention | Confirmed | [PAI-AGT-004](watchers.md) |

## Gaps and issues found (2026-12-11)

To be registered in [ISSUES.md](../ISSUES.md) by the index owner.

| Type | Severity | Finding | Where |
|---|---|---|---|
| bug | High | Watch pattern ReDoS: `(a\|aa)+$` passes the nested-quantifier heuristic and takes exponential time on the device (1.58 s at 32 chars, run), executed in an uncancellable thread; patterns come from the planner without approval | `src/pai/watch/models.py` `_CATASTROPHIC`; `device/src/pai_device/watch/checks.py:19,27-41` |
| gap | High (needs verification) | `execute_action` creates the task without the `confirming_builtins` check that only `create_initialized` applies, so an agent granted an ask-first built-in (`image.describe`, `document.generate_*`, `document.ocr`, web readers) may run it with no approval dialog | `orchestration/orchestrator.py:1372-1425`, `tasks/manager.py:141,697`, `app_context.py:476-477` |
| gap | Medium | `trusted_output=("watch.",)` treats log-derived text (`matched`, `progress`, `detail`) as trusted for taint; the line comes from a file the monitored job writes | `watch/plugin.py` PLUGIN, `watch/service.py` `clean_sample` |
| gap | Low | The agent's tool `args` are stored in `agent_runs.events` for 30 days (a typed secret would be kept) | `agent/loop.py` ACTION emit, `agent/store.py`, `agent/runtime.py` `saved_retention_days` |
| gap | Low | Tool failure text reaches the model boundary-escaped but unfiltered and unwrapped | `agent/loop.py` `_failed` |
| gap | Low | No test for denial of `watch.`, `transfer.`, `channel.` prefixes | `tests/agent/test_protocol_and_tools.py:56`, `test_runtime.py:276` |
| gap | Medium | "Vision/OCR fallback from screenshots when the tree is unusable" in COMPUTER_CONTROL.md is not implemented; screenshots are discarded | `agent/computer.py` |
| debt | Low | `pai/agents` is initialized at boot, never started, never called, internally broken (`self.kernel` never set) and untested | [PAI-AGT-005](legacy_agents.md) |
| doc | Low | `agent/README.md` says image input is unsupported; CLAUDE.md names prompt v1.1.0; `COMPUTER_CONTROL.md` cites an untracked `.idea/` spec | `agent/README.md`, `agent/COMPUTER_CONTROL.md` |

## What was NOT audited

The device-side `computer_control` plugins (C++/Kotlin), the Flutter Agents and Watches screens (`flutter test` not run), push delivery (`PushService`), `GET /watches` route internals beyond reading, the terminal feature
that shares the agent screen, `device/src/pai_device/agent/agent.py` apart from the two watch hooks, authorization internals (`OriginPolicy` read only), and any live LLM-driven agent run.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited: five documents, tests run, claims checked |

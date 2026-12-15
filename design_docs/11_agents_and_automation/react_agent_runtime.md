# ReAct Agent Runtime

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-AGT-001 |
| Title | `AgentRuntime`, `ReactLoop`, `AgentRun`: lifecycle, budgets, persistence, REST/WS surface |
| Module | [11 Agents and automation](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (tests run 2026-12-11, section 6) |
| Owner | Agents |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [agent_tools_and_safety.md](agent_tools_and_safety.md), [computer_control_contract.md](computer_control_contract.md), [usage_limits_and_cost_tracking.md](../10_llm_and_voice/usage_limits_and_cost_tracking.md), `src/pai/agent/README.md` (linked, not copied) |
| Related ADRs | none yet |
| Implementation References | `src/pai/agent/runtime.py`, `loop.py`, `run.py`, `models.py`, `events.py`, `store.py`, `protocol.py`, `handlers.py`, `plugin.py`, `src/pai/api/routes/agents.py`, `src/pai/app_context.py:333-348`, `prompts/agent/react/` (current v1.2.0), table `agent_runs` |

## 2. Problem Statement

Open-ended goals ("find this playlist", "turn on Bluetooth") need observe-act-check loops that run for minutes, can be talked to,
survive a restart and cannot run away.

## 3. Current Implementation

### 3.1 Spawning and supervision

- Entry points: `POST /agents` (403 `agent_plugin_disabled` unless the user enabled the built-in `agent` plugin; `tools: []` or `["auto"]` lets `suggest_tools` choose) and the
  planner-facing built-ins `agent.start|message|status|cancel|list` (`agent/handlers.py`, declared in `agent/plugin.py`, family `agent`, user-switched, `agent_plugin_info()`).
- `AgentRuntime.spawn`: reads the user's live capabilities (`CapabilitySource.describe`), resolves the requested tool names/globs (`resolve_tool_patterns`), builds a `ToolRegistry`
  of `CapabilityTool`s, enforces limits with no `await` between check and insert (`RuntimeLimits`: **3 per user, 20 total**, 100 finished kept, 1 h TTL, 30 days saved), persists, and starts
  one asyncio task `_supervise` per agent. `_supervise` sets `current_user` so the agent's LLM calls count as the user's usage, opens a trace `agent.run`, maps `UsageLimitExceeded` to
  `failed: usage_limit_reached`, any other exception to `failed: internal_error: <Type>`, and always ends in a terminal state.
- Everything the runtime exposes is scoped to the owner; another user's id is a plain `AgentNotFound` (404).

### 3.2 The loop (`ReactLoop.run`)

Per step: honour pause/cancel (cooperative, at the step boundary) -> check the wall-clock deadline -> inject live user messages as `USER MESSAGE (live...)` -> one model call (retry `llm_retries`,
total bounded by the remaining time) -> parse (`protocol.parse_reply`: one JSON object, fence and chatter tolerated; bad replies come back as `FORMAT ERROR`, `max_format_errors` in a row fail the run)
-> thought passed through the response filter (empty text skipped) -> control tool (`say`, `ask_user`, `finish`) or capability tool -> result wrapped in `<<<BEGIN_TOOL_RESULT tool=...>>>` with our
markers neutralised. History keeps the last `history_full_observations` (6) results in full and collapses older ones; a character budget (150 000) applies newest first.

`AgentLimits` (hard ceilings): `max_steps` 25 (<=100), `max_runtime_seconds` 1800 (<=4 h), `tool_timeout_seconds` 300 (includes waiting for an on-screen approval), `ask_timeout_seconds` 900,
`observation_max_chars` 4000, `max_format_errors` 3, `llm_retries` 2, `temperature` 0.2, `max_tokens` 1200.

### 3.3 Events, talking, persistence

- `EventLog` (2000 events, replay by sequence number, closes with the run); `GET /agents/{id}/events` is SSE with `Last-Event-ID`; `WS /agents/{id}/ws?token=` takes login JWTs only.
  States: pending, running, waiting_user, paused, completed, failed, cancelled. Low-volume kinds are also published on the event bus as `agent.<kind>` without tool arguments.
- `SqlAgentStore` saves the record (spec, tools, steps, last 300 events) after STATE / OBSERVATION / QUESTION / USER / FINAL events; at startup a run that was going comes back **PAUSED** with
  `pause_reason: server_restart`; `resume` rebuilds the tools from what the user has now and re-seeds the loop from saved events, telling the model the world may have changed and that an
  interrupted call may or may not have happened. When a user's device disconnects, agents bound to it are paused (`device_offline`).
- Push notifications on question, finish, failure (`PushNotifier`, shared with watches).

## 4. Implementation Status

Implemented, **Verified**. Evidence: `.venv/bin/python -m pytest tests/agent tests/watch device/tests/test_watch.py tests/prompts/test_agent_react_prompt.py -q -p no:cacheprovider`: **204 passed in 11.48 s**
(`tests/agent`: 10 test files, 99 test functions, including `test_wiring.py` which boots the real app and runs an agent through the real orchestrator, `test_agent_persistence.py`, `test_pause_on_device_loss.py`).

## 5. Known Limitations

- One process; runs are not distributed. A run that was mid-step at a restart is not replayed (README of the package says so too).
- Cancelling stops waiting for an in-flight tool; the underlying task can still finish on the device.
- The model is called with no native tool API and no token streaming (one completion per step).
- `AgentEvent` ACTION records the full tool `args` and the saved record keeps them in the `agent_runs` table for up to 30 days (`runtime.py` `saved_retention_days`; `loop.py` ACTION emit). Anything the agent typed into a tool (for example `computer.type`) is therefore stored. Prompt rule 5 forbids typing secrets unless the user supplied them.
- Failure text from a tool (`ERROR from <tool>: ...`, from `_failed`) is boundary-escaped but is not passed through the observation filter nor wrapped as DATA (`loop.py` `_failed`); only successful output is filtered. Needs verification of whether a device can put attacker text there.
- Documentation drift: the package README says image input is not supported by the LLM layer (it is, `LLMMessage.images`); CLAUDE.md cites the COMPUTER CONTROL rules in prompt v1.1.0 (current is v1.2.0).

## 6. Tests

`tests/agent/` (scripted LLM and recording capability source): `test_loop.py` (24), `test_runtime.py` (22), `test_agent_api.py` (13), `test_protocol_and_tools.py` (13), `test_agent_persistence.py` (11),
`test_computer_observation.py` (7), plus builtin plugin, trace, device-loss and wiring tests; `tests/prompts/test_agent_react_prompt.py`. All in the 204-test run above.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |

## 8. Deep audit 2026-12-11

Bounds, retries, denial handling, injection tests and cost ceilings: [agent_loop_bounds_audit.md](agent_loop_bounds_audit.md) (PAI-AGT-007). Every budget has a hard ceiling and every loop path terminates (ran). There is no per-run token or cost budget; worst case 600 model calls and about 3.7 M prompt tokens per run, three runs per user. The runtime deadline restarts at each resume. Status stays Verified for the tested behaviour.

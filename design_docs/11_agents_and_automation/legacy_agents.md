# Legacy `pai.agents` (BaseAgent, AgentManager)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-AGT-005 |
| Title | The older `src/pai/agents/` stubs: what they are and whether anything uses them |
| Module | [11 Agents and automation](README.md) |
| Status | Deprecated (de facto): initialized at boot, does nothing |
| Implementation status | Partially Implemented stubs (not functional); no tests |
| Owner | none |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [react_agent_runtime.md](react_agent_runtime.md) (the real runtime, package `pai/agent`, singular) |
| Related ADRs | none yet (candidate: delete or revive) |
| Implementation References | `src/pai/agents/base.py`, `conversation.py`, `productivity.py`, `manager.py`, `src/pai/app_context.py:15,138,304`, `src/pai/orchestration/orchestrator.py:144,167,241,1670`, `src/pai/api/routes/system.py:83,775` |

## 2. Purpose

Confirm what the plural package does and whether it is used, so it can be kept, wired or deleted deliberately.

## 3. Current Implementation

- `AgentManager(Manager)` is created in `app_context.py:138`, passed to the orchestrator (`orchestrator.py:167`), initialized with it (`orchestrator.py:241`) and shut down with it (`:1670`). Initialization instantiates `ConversationAgent` and `ProductivityAgent` and registers their capability lists; **`AgentManager.start()` is never called**, so both report `_running = False`.
- **Nothing calls it afterwards.** `grep` over `src/` and `tests/` finds no caller of `send_goal`, `route_goal`, `handle_agent_event` or `get_agent_status` outside the package. The only reader is the system summary (`system.py:775-779`), which reports `{"agents": 2}`.
- **It cannot work if called.** `BaseAgent.use_plugin`, `store_memory` and `recall_memory` read `self.kernel`, which no code ever assigns (`AttributeError`, not the intended `RuntimeError`, `base.py:66`). `ConversationAgent.handle_event(self, event)` has a different signature from the abstract `handle_event(event_type, data)`;
  `AgentManager.route_goal` routes to agent names that do not exist (`travel_agent`, `health_agent`, `coding_agent`, `finance_agent`, `automation_agent`, `communication_agent`, `research_agent`), so every route but `productivity_agent` raises "Agent ... not found".
  `ProductivityAgent` has two unused methods (`_schedule`, `_manage_todo`) and calls plugin names (`calendar`, `task_manager`, `notification`) through a `kernel.plugin_manager.execute_plugin` that is not part of the current `PluginManager` (not verified further).
- The two packages are independent: `pai/agent` does not import `pai/agents` (README of `pai/agent` says the same).

## 4. Implementation Status

Stubs only; no tests reference `AgentManager`, `BaseAgent`, `ConversationAgent` or `ProductivityAgent` (`grep` in `tests/`: no match). Not run. CLAUDE.md describes it correctly as "older stubs".

## 5. Known Limitations and Recommendation

It adds an initialized manager, two idle objects and a line in `GET /system` for no behaviour, and its name invites confusion with the real runtime. Recommendation (owner's decision, ADR): delete the package and the `agent_manager` constructor argument, or record why it stays.

## 6. Tests

None.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |

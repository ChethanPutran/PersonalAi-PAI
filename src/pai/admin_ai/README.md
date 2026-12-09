# pai.admin_ai — the admin panel's AI (read-only troubleshooting assistant)

An administrator asks about an error ("why did this fail?") and the assistant investigates the way a person would: it reads
the recorded request (plan, what each step did, errors, causal graph, diagnosis, device and plugin state) and explains.

```
admin panel  floating Ask AI bot on every tab / "Ask AI" buttons (Traces, Graph)
   │  POST /system/ai/ask {question, trace_id?, history[]}   (admin only, SSE)
   ▼
AdminAssistant.ask ── short ReAct loop (≤ 8 tool calls, ≤ 180 s) ── LLMRouter route "admin_ai"
   │  one JSON action per reply (same protocol as pai.agent)      (unset = the default model)
   ▼
tools.py (READ-ONLY): list_traces, trace_steps, trace_errors, trace_graph, diagnose, devices
```

Events: `step` {tool,args,thought}, `result` {tool,ok,chars}, then `answer` {text} or `error` {message}.

## Rules

- **Read-only.** No tool changes anything, runs a capability, approves, enables or contacts a device; the prompt says the
  same. Fixes are proposed as text. Adding a tool that writes needs its own approval design; `tests/admin/test_admin_ai.py`
  fails if a tool name looks like an action.
- **Admin only** (`get_current_admin`); history is bounded (10 turns, 4000 characters each).
- **Tool output is untrusted DATA** (users' goals, page text, model replies, error strings): inspected by `PromptGuard`,
  wrapped in `<<<BEGIN_TOOL_RESULT>>>` boundaries with boundary markers neutralised, cut to 6000 characters. The answer is
  sanitised like any reply (secrets redacted). Traces are already redacted when stored.
- **Where the data goes.** The model sees trace contents. `llm_routes.admin_ai` (config.yaml, or Settings) picks the model;
  point it at your own model if traces must not leave the machine. Unset = the default model.
- **Usage** is the calling admin's own (`CostTracker.current_user`), so per-user limits and the cost ledger apply.
- The `devices` tool exposes only `allowedPaths`, `deniedPaths` and `readOnly` from a plugin's settings.

Prompt: `prompts/admin/assistant` (versioned like any other). Tests: `.venv/bin/python -m pytest tests/admin/test_admin_ai.py
tests/prompts/test_admin_assistant_prompt.py -q`; `node --test tests/admin/js/ai_chat.test.mjs`.

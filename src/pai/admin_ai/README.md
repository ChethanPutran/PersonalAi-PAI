# pai.admin_ai — the admin panel's AI (read-only troubleshooting assistant that suggests fixes)

An administrator asks about an error ("why did this fail?") and the assistant investigates the way a person would: it reads
the recorded request (plan, what each step did, errors, causal graph, diagnosis, device and plugin state) and explains. When the cause is in PAI's own code, config or a prompt, it also **proposes the fix as a diff**
(text only): it searches and reads the real source first, and the administrator reviews and applies it through the normal PR flow.

```
admin panel  floating Ask AI bot on every tab / "Ask AI" buttons (Traces, Graph)
   │  POST /system/ai/ask {question, trace_id?, history[], page?{title,route,text}}   (admin only, SSE)
   ▼
AdminAssistant.ask ── short ReAct loop (≤ 12 tool calls, ≤ 180 s) ── LLMRouter route "admin_ai"
   │  one JSON action per reply (same protocol as pai.agent)      (unset = the default model)
   ▼
tools.py (READ-ONLY): list_traces, trace_steps, trace_errors, trace_graph, diagnose, devices
source.py (READ-ONLY): search_code, read_source, list_files, file_outline, read_symbol, find_references, tests_for
```

Events: `step` {tool,args,thought}, `result` {tool,ok,chars}, then `answer` {text, refs?} or `error` {message}.
`refs` are the `path:line` references in the answer, kept only for source files the assistant really read or found (no invented
paths); the bot shows them as copyable chips. The bot also has Copy buttons (whole answer, each code block) and keeps the
conversation in the browser's localStorage (`pai.admin.ai.v1`, last 40 messages) across reloads; sign-out clears it.

`page` is the open tab (title, route, visible text up to 8000 characters) sent by the widget on every question; it reaches the
model as a labelled `SCREEN CONTEXT` data block, so "what is on this page?" has an answer. Untrusted like tool output.

## Rules

- **Read-only.** No tool changes anything, runs a capability, approves, enables or contacts a device; the prompt says the
  same. Fixes are proposed as text (a ```diff the admin applies themselves); the assistant never claims to have applied one. Adding a tool that writes needs its own approval design; `tests/admin/test_admin_ai.py`
  fails if a tool name looks like an action.
- **Admin only** (`get_current_admin`); history is bounded (10 turns, 4000 characters each).
- **Tool output is untrusted DATA** (users' goals, page text, model replies, error strings): inspected by `PromptGuard`,
  wrapped in `<<<BEGIN_TOOL_RESULT>>>` boundaries with boundary markers neutralised, cut to 6000 characters. The answer is
  sanitised like any reply (secrets redacted). Traces are already redacted when stored.
- **Where the data goes.** The model sees trace contents. `llm_routes.admin_ai` (config.yaml, or Settings) picks the model;
  point it at your own model if traces must not leave the machine (every route has its own provider + model).
- **Usage** is the calling admin's own (`CostTracker.current_user`), so per-user limits and the cost ledger apply.
- **Source access** (`source.py`): only `src/pai`, `device/src`, `device/tests`, `prompts`, `plugin_registry/plugins`, `frontend/lib`, `tests`, `docs`
  and a few root files, source suffixes only; `.env`, `overrides.yaml`, keys, anything outside the repo or behind a symlink is refused,
  secret-looking values are masked, reads are cut to 160 lines / 7000 characters (`read_symbol`: one whole function or class, 300 lines / 12000 characters; `find_references` 40 matches). File text is untrusted DATA like any tool result.
  The prompt requires a diff to be based only on lines the assistant read.
- The `devices` tool exposes only `allowedPaths`, `deniedPaths` and `readOnly` from a plugin's settings.

Prompt: `prompts/admin/assistant` (versioned like any other). Tests: `.venv/bin/python -m pytest tests/admin/test_admin_ai.py
tests/prompts/test_admin_assistant_prompt.py -q`; `node --test tests/admin/js/ai_chat.test.mjs`.

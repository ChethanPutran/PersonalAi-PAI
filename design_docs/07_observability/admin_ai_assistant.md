# Admin AI Assistant

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-005 |
| Title | The read-only troubleshooting assistant in the admin panel |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/admin/test_admin_ai.py`, 27 passed; live-model test `test_admin_ai_live.py` not run) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [failure_analysis.md](failure_analysis.md), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md); package README `src/pai/admin_ai/README.md`; prompt `prompts/admin/assistant` |
| Implementation references | `src/pai/admin_ai/{assistant,tools,source,devices}.py`, `api/routes/admin_ai.py` (`POST /system/ai/ask`), `llm/router.py` (`ROUTE_ADMIN_AI`) |

## 2. Problem

Admins debugging a failed request need explanation and a proposed code fix without the assistant being able to change anything.

## 3. Current implementation

- `POST /system/ai/ask` (SSE; admin only via `get_current_admin`; 503 if the assistant is not wired). Body: question (<= 2000 chars), optional `trace_id`, `history` (<= 20 turns in the model, 10 turns x 4000 chars used), `page` (open admin tab, text <= 8000 chars). Events: `step`, `result`, then `answer` (with `refs`) or `error`.
- `AdminAssistant.ask` (`assistant.py:~110`): a short ReAct loop (<= 12 tool calls, <= 180 s, same one-JSON-action protocol as `pai.agent`) on LLM route `admin_ai` (unset = default model). Identical repeated calls are refused; plain prose is accepted as the answer; broken JSON is salvaged or retried twice; at the budget it is forced to answer. Usage is attributed to the calling admin (`current_user`), so cost ledgers and limits apply.
- Tools (`tools.py`): `list_traces`, `trace_steps`, `trace_errors`, `trace_graph`, `diagnose`, `devices`; plus `search_code`, `read_source` and the navigation tools `list_files`, `file_outline`, `read_symbol` (a whole function or class by name, up to 300 lines), `find_references` (defined / imported / used / tested, counted) and `tests_for` (`source.py`) when a `SourceReader` is wired; `device/tests` is now readable too. Prompt `admin.assistant` v1.2.0 says when to use them (read the whole function and check callers and tests before judging; answer "is this bug real" with a failing input). No git history tool: it would need to run a program, and this module only reads files. All read-only; outputs bounded (rows 20, strings 300, observation 6000 chars).
- **Code references for self-healing**: `trace_errors` rows carry `origin` and `code_refs` (from the failing span's `error_origin`/`code_refs`, see [tracing_architecture.md](tracing_architecture.md)) and `diagnose` adds `code_refs` of the root-cause node (`tools.py` `refs_of`). Both tool descriptions tell the model to `read_source` those locations before suggesting a diff. The admin assistant prompt was NOT bumped; the tool descriptions carry the instruction. Tests: `tests/admin/test_admin_ai_code_refs.py` (5), which also opens the exact line through `SourceReader`.
- **Source access** (`source.py`): allow-listed folders (`src/pai`, `device/src`, `prompts`, `plugin_registry/plugins`, `frontend/lib`, `tests`, `docs`) and four root files; source suffixes only; `SECRET_NAME` refuses `.env`, `*secret*`, `*credential*`, `*private*`, `.pem`, `.key`, `overrides.yaml`; paths are resolved so a symlink leaving the allow-list is refused; `..` refused; secret-looking values on a line are masked (`mask`); reads <= 160 lines / 7000 chars; search <= 20 matches, files <= 400 kB.
- **Untrusted data handling**: every tool result passes `PromptGuard.inspect_request(tool_results_block=...)`, is wrapped by `wrap_observation` with boundary markers neutralized; the page text and history are boundary-escaped; the final answer goes through `sanitize_response`. `refs` (`path:line`) are kept only for files a tool actually returned.
- **Read-only claim** (README, CLAUDE.md): confirmed by reading `tools.py` and `source.py` (no write, subprocess, network or capability call; `devices` returns `allowedPaths`/`deniedPaths`/`readOnly` only, `devices.py`), and `test_the_tools_are_read_only_and_the_catalog_lists_them_and_the_answer_tool` fails if a tool name looks like an action. Fixes are text diffs for the admin to apply.

## 4. Status with evidence

`.venv/bin/python -m pytest tests/admin/test_admin_ai.py -q -p no:cacheprovider`: **27 passed** (tool views, read-only catalog, ReAct loop, boundaries, history bounds, route is admin only, source limits, symlink not followed, masking, answer refs). A RuntimeWarning (`Lifecycle._do_emit` never awaited) appears in the route test. The JS chat test (`node --test tests/admin/js/ai_chat.test.mjs`) and the prompt test were not run.

## 5. Known limitations

- Trace contents (goals, prompts, device errors, any unredacted `error` strings: see [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md)) are sent to the configured model; the default is the main provider. Nothing enforces a local model.
- `trace_steps`/`trace_errors` read `error` fields that are not secret-redacted at storage; only the prompt guard and the final-answer sanitizer stand between them and the model/admin.
- `SECRET_VALUE` masks values of 6+ characters after `password|secret|api_key|token|authorization` plus `=`/`:` only; other secret shapes in files under `tests/` or `docs/` could be shown.
- `devices` accepts any `user_id` (admins only, by the route); there is no per-admin scoping.
- Conversation history is trusted from the browser (localStorage, boundary-escaped) and can be forged by an admin: harmless for an admin-only tool.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | `trace_errors` and `diagnose` return code references | Let the assistant open the failing source line |
| 2026-12-11 | 1.x | Source navigation tools (`list_files`, `file_outline`, `read_symbol`, `find_references`, `tests_for`), `device/tests` readable, prompt v1.2.0 | Make the assistant usable as a code-review verifier (an overnight local-model review reads a finding's whole function and its callers instead of a 160-line window). Tests: `tests/admin/test_admin_ai.py` (navigation, ambiguity, folder limits) |
| 2026-12-22 | 1.3 | `packages/` is readable; hits in `packages/<name>/tests/` count as tests; `tests_for` names a package module by its import name | The tracer, causal engine, code review engine, bus, prompts and provider chain moved to `packages/` and the assistant could no longer open them (ISS-0402) |

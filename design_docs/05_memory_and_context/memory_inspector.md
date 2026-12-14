# Memory Inspector (dev-only admin tab)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-010 |
| Title | Admin "Memory" tab: what every memory layer stores and what each recall returned |
| Module | [05 Memory and context](README.md) |
| Status | Approved |
| Implementation status | Implemented; backend and pure-JS model tested; the page was driven in headless Chrome against the real app (seeded memory, every tab, no console errors) |
| Created / Updated | 2026-12-14 / 2026-12-14 |
| Version | 1.0 |
| Related | [memory_stores.md](memory_stores.md) (PAI-MEM-005), [memory_safety_guard.md](memory_safety_guard.md) (PAI-MEM-003), [admin_plugin_lab.md](../02_plugin_system/admin_plugin_lab.md) (PAI-PLG-014, same gate) |
| Implementation references | `memory/recall_log.py`, `memory/inspector.py`, `memory/manager.py` (`_recall_logged`, `recall_log`), `api/routes/dev_memory.py`, `api/admin/static/js/views/memory.js`, `memory_model.js` |

## 2. Problem Statement

There was no way to see what short-term, episodic, semantic (vector), long-term, procedural and knowledge-graph memory held for an account, nor what context a request's recall actually pulled into the planner and reply prompts. Debugging "why did it answer like that" meant reading SQLite files and traces by hand.

## 3. Goals and Non-Goals

### Goals
- Per account, list the rows of every layer and show per-layer totals and availability.
- For every recall (planner and reply each recall once per request): the question, the items found per layer, what `recall_for_prompt` left out, and the exact text offered to the prompt, linked to the trace.
- Dev servers only; read-only.

### Non-Goals
- Editing, deleting or re-recalling memory (the one DELETE empties only the in-memory recall log).
- Showing quarantined rows (the stores hide them; the guard's refused writes are listed separately, preview only).
- Persisting the recall log.

## 5. Proposed Design

1. **Recall log.** `MemoryManager.recall` and `recall_for_prompt` share `_recall_logged`, which appends a `RecallRecord` (typed: user, session, `trace_id`, query, limit, duration, the `RecallResult`, sanitizer drop counters) to `MemoryManager.recall_log`, a ring buffer of 200. `recall_for_prompt` then attaches the formatted block (cut at 8000 characters), `include_failed` and the counts it filtered (failed, stale, duplicate). Items are the already re-sanitized recall output, the same text a prompt may receive. Held in RAM only; lost on restart. **Off by default**: `app_context` switches `recall_log.enabled` on only when `admin.dev_tools` is on and `app.environment` is `development`; otherwise nothing is recorded (a production server keeps no recalled text, and `tests/leaks/test_memory_growth.py` caught the 200-record log as growth before this).
2. **Inspector** (`memory/inspector.py`): one function per layer using the stores' existing read methods (`short_term.get_recent`, `episodic.get_recent/count`, `long_term.retrieve/count_preferences`, `vector_store.get_by_metadata/search/count` scoped by `user_id`, `procedural.data.users[user]`, `knowledge_graph.get_user_graph`). Typed views (`LayerView`, `MemoryItemView`, `ProcedureView`, `GraphEdgeView`); text cut at 4000 characters, metadata strings/depth/width bounded. A layer that is disabled or fails comes back `available=false` with a note, never a 500.
3. **Routes** (`/system/dev/memory/*`, all GET but one): `users`, `overview?user_id`, `layers/{layer}?user_id&limit&q&session_id`, `quarantine?user_id`, `recalls?user_id&limit`, `recalls/{id}`, and `DELETE recalls`. 404 unless `admin.dev_tools` AND `app.environment == "development"`; admin only (the Plugin Lab gate, `require_dev_tools` + `get_current_admin`). An admin may read any account's memory: that is the reason for the double gate.
4. **UI**: nav item Memory under Develop (`dev: true`, hidden unless dev tools are on). Account picker, layer cards with totals, tabs Recalls / each layer / Refused writes, a row filter, semantic search by meaning, and a recall detail with the prompt text and a copy button. Every stored string is set as text, never HTML.

## 8. Implementation Status

Implemented. The graph tab shows "not reachable" when Neo4j is down, as the store reports `_available`.

## 9. Testing and Validation

- `.venv/bin/python -m pytest tests/memory/test_recall_log_and_inspector.py tests/admin/test_dev_memory_inspector.py -q`: log is bounded, newest first, per user; recall (plain and for a prompt) is logged, a recall with no user is not; layers are per user and reads change nothing; a failing store is reported; long text is cut; refused writes are listed per user; the routes 404 outside a dev server, refuse non-admins and serve the layers and recalls end to end.
- `node --test tests/admin/js/memory_model.test.mjs` (also run by `tests/admin/test_js_units.py`).

## 10. Known Limitations and Future Work

- The recall log is process-local and bounded; with several workers each has its own.
- The vector layer lists in store order (no recency order); short-term and episodic are newest first.
- Totals: short-term reports the rows returned (no count method); the graph reports edges returned (limit 200).
- The admin CSP is `style-src 'self'`: inline `style=` attributes are blocked, so the view styles itself only through classes in `css/memory.css` (found in the browser check; the same problem in the Code Review, Traces and Devices views was fixed with `css/dev_views.css`, ISS-0319).
- Recalls from `assist.py` (the `memory.*` capability) are logged like any other recall, without a prompt block.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-14 | Added |
| 1.1 | 2026-12-14 | Semantic and graph tabs checked in Chrome against a real Chroma index and a real Neo4j 5.22 (rows, `HAS_PROFILE` edge, search by meaning with distances) |

## 12. References
- [memory_stores.md](memory_stores.md), [recall_for_prompts.md](recall_for_prompts.md), [admin_plugin_lab.md](../02_plugin_system/admin_plugin_lab.md)

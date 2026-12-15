# Trace Overview (what one request did, on one page)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-009 |
| Title | Admin Traces "Overview": tool calls, model calls, memory, tasks and planner input of one request at a glance |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/admin/js/trace_overview_model.test.mjs`, `tests/admin/test_trace_chain.py`, headless Chromium run) |
| Created / Updated | 2026-12-15 / 2026-12-15 |
| Version | 1.0 |
| Related | [execution_trace.md](execution_trace.md), [trace_diagnostics.md](trace_diagnostics.md), [tracing_architecture.md](tracing_architecture.md), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md) |
| Implementation references | `src/pai/api/admin/static/js/trace_overview_model.js`, `js/views/trace_overview.js`, `js/views/traces.js`, `css/traces.css`, `src/pai/observability/chain.py`, `GET /system/traces/{id}/chain` in `src/pai/api/routes/observability.py`, `tests/admin/admin_helpers.py::seed_overview_traces` |

## 2. Problem Statement

To see what a request did, an admin had to find the right span in the tree and click each one: the tool input sits on
`task_runner.run:*`, the output on the executor span or the `tool.result` event, the authorization on `task_runner.authorize`,
the approval wait on `task.confirm`, the plan on `planner.create_plan_internal` (or a `plan_same_as_span` pointer), what the
planner was shown on `decomposer.decompose`, every memory store read on its own span. An agent run is worse: each tool call's
input and output live in ANOTHER trace (the orchestrator traces the call under the agent's `call_id`), so the admin had to
copy ids between traces.

## 3. Goals and Non-Goals

### Goals
- One "Overview" tab, the default when a trace opens, showing at a glance: tool calls (capability, plugin, device, input,
  output or error, status, duration), memory reads and writes with counts, model calls (route, provider/model, tokens, cost,
  latency, ttft, finish reason, prompt and response collapsed), the plan's tasks per planning round (stages, replans), and
  what the planner was shown (prompt id/version, capabilities offered, families left out, plan produced) plus the route
  decision and strategy.
- Every row opens its span in the existing tree; the tree and detail pane are unchanged ("Spans" tab).
- Include the linked traces (agent tool calls, an agent run the request started) so an agent run reads as one page.
- Show only what the trace stores (values were masked by the executors and redacted by the tracer when recorded).

### Non-Goals
- No new tracing, no new span attributes, no change to the trace file format.
- No re-reading of raw values from anywhere else; no "View complete" inside the overview (the span's detail pane has it).
- Linking a pending-question answer to the request that asked (no id links them today), or a plan resume to its first run.

## 4. Current Implementation

### 4.1 Classification (pure, `trace_overview_model.js`)
`buildOverview(events, {traceId, linked})` builds the tree with `trace_tree.buildFlatTree` (so node ids match the tree) and
returns `{route, planner, tasks, tools, llm, memory, links, totals}`; every row has `{traceId, nodeId}`.
- **Tool calls**: one row per `task_runner.run:*` span, per `orchestrator.execute_action` trace root, per executor span outside
  both, and per `tool.*` event outside all of them. Input: run span `parameters`, else executor `parameters`, else the
  `tool.call` parameters. Output: the executor span `result` (a `task_result_view` is unwrapped to `output`/`error`), else the
  `tool.result`, else `dag.task` / submit `result`. Status: `denied` (authorize `effect: deny` or "Authorization denied"),
  `cancelled` / `denied` (a `task.confirm` that ended in error), `awaiting_confirmation` (a `task.confirm` still open or
  `outcome: waiting`), `timeout` (`cancel_sent_on_timeout` or timeout text), `failed`, `running`, `completed`.
- **Tasks**: one group per planning round: the initial plan (`orchestrator.planner` / `planner.create_plan_internal` `plan`,
  following `plan_same_as_span`), each `orchestrator.stage` (its `plan`), each `orchestrator.replan` (its inner plan; run ids
  are `r<attempt>_<id>`). Steps are matched to `dag.task:*` spans by task id within the same stage/replan scope; a plan step
  with no span is `not run`; a span not in the plan is appended. `chat.reply` takes `orchestrator.chat_reply`.
- **Planner**: one row per `decomposer.decompose` with prompt id/version, `retrieval_shown_ids` (else `capabilities`),
  `retrieval_of` / `capability_count`, `retrieval_hidden_families`, the raw response and the plan of its
  `planner.create_plan_internal`, `planner.verify.valid`. **Route**: `orchestrator.route` (`route`, `how`),
  `orchestrator.strategy`, `orchestrator.planner.fast_chat_path`.
- **LLM**: every `llm.request`/`llm.response` pair; purpose from the nearest non-`router.*` ancestor (route, planner, reply,
  agent, capability selection); tokens from flat attributes or `usage`.
- **Memory**: spans of `short_term|long_term|episodic|vector_store|procedural|knowledge_graph|memory` whose operation is a read
  (`get*`, `search*`, `retrieve`, `query`, `recall`) or a write (`add*`, `set_*`, `remember_interaction`, `consolidate`,
  `delete*`, `clear`); `initialize`/`shutdown` are left out. Count: `result_count` / `returned` / `row_count` / sum of
  `counts`; writes count a record id; `quarantined` and errors are flagged; store reads under `memory.recall` are nested.

### 4.2 Linked traces (`pai.observability.chain`, `GET /system/traces/{id}/chain`)
Admin only (same dependency as every trace route), read-only, bounded (`MAX_LINKED_TRACES` 40, `MAX_CHAIN_DEPTH` 3). Response
`TraceChain{trace_id, linked: [LinkedTrace{trace_id, relation, parent_trace_id, via_span_id, label, summary, events}], truncated}`.
Relations: `agent_tool_call` (an `agent.tool_call` span's `call_id`), `agent_run` (an `agent.start` result's `agent_id` ->
`agent_<id>` and its `_resumed_<time>` traces), `parent_agent_run` (an execute_action trace whose id is `<run>:<step>:<x>`,
confirmed by the parent's `agent.tool_call`). Children are merged into the overview's sections (each row labelled "agent step
N · tool"); a parent is only listed as a button. The endpoint returns events, not a classified overview: classification stays
in one place (the JS model), so the Python side cannot drift from what the page shows.
Why a backend endpoint at all: the browser already receives a whole trace from `GET /system/traces/{id}` (not paged), but the
linked traces are other files; finding a parent run needs the store's trace list, and one bounded call is simpler than N.

### 4.3 View (`views/trace_overview.js`, `views/traces.js`)
"Overview | Spans" tabs under the stats strip; the choice is remembered (`localStorage pai.traces.view`), Overview by default.
The "plan versus what happened" table shows only in Spans. Long values (> 400 characters) start collapsed with their size;
prompts and responses always start collapsed and are built only when opened. JSON is pretty-printed with `pretty.jsonTree`.
No inline styles (admin CSP); classes in `css/traces.css`. Clicking a row (or Enter) switches to Spans, expands the span's
ancestors and selects it, in the linked trace when the row came from one.

## 8. Implementation Status

Implemented (this change). Verified in headless Chromium against `tests/admin/serve_isolated.py` with
`seed_overview_traces` (a staged/replanned request with a denied step, a step awaiting approval, a timeout, memory and three
model calls, plus an agent run with a linked tool-call trace): all sections render, a row opens its span, a linked row opens
the linked trace, the parent run is listed, no console errors.

## 9. Testing and Validation

- `node --test tests/admin/js/trace_overview_model.test.mjs` (13): route/strategy, planner input (retrieval and full list,
  `plan_same_as_span`), tool rows (completed, denied, awaiting approval, timeout, failed, builtin output, replan scope), task
  groups (plan, stage, replan with renamed ids, not-run marker), LLM rows, memory reads/writes/quarantine, totals, linked agent
  tool call merged, parent not merged, empty input.
- `.venv/bin/python -m pytest tests/admin/test_trace_chain.py -q` (8): agent run -> tool calls, tool call -> parent run, request
  -> agent run and resumed run, missing linked traces skipped, no links, the bound, the route is admin only (401/403/200/404),
  the demo seed.
- `tests/admin/browser/screenshots.mjs` checks the overview opens by default and that the Spans tab brings the tree back.

## 10. Known Limitations and Future Work

- While a running trace streams events, the overview is rebuilt on each refresh; an expanded prompt closes again.
- A value the tracer cut (`…[+N, full:REF]`) is shown cut; open the span for "View complete".
- An `llm.response` without its `llm.request` is not a model call in the tree (pre-existing `buildFlatTree` pairing), so it
  is not in the overview either; providers always write both.
- Request -> agent run links need the `agent.start` result to carry `agent_id` (it does today); a pending-question answer and
  a plan resume are not linked (no id ties them to the first request).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-15 | 1.0 | Initial document | Admin asked for one page instead of clicking through spans |
| 2026-12-15 | 1.1 | Fix ISS-0353: the chain route test installs its own tracer store (it read whatever process-wide tracer an earlier test left, `None` in the full CI run). Proof: `tests/admin` + `tests/server` in one process pass | CI "backend tests (main)" failed since #437 |

## 12. References

[execution_trace.md](execution_trace.md) (trace API), [trace_diagnostics.md](trace_diagnostics.md) (`set_attribute_once`,
tool-result modes), `src/pai/agent/loop.py` (`call_id`), `src/pai/observability/views.py` (`task_result_view`).

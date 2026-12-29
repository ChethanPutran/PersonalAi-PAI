# Trace Overview (what one request did, on one page)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-009 |
| Title | Admin Traces "Overview": tool calls, model calls, memory, tasks and planner input of one request at a glance |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/admin/js/trace_overview_model.test.mjs`, `tests/admin/js/trace_latency_model.test.mjs`, `tests/admin/test_trace_chain.py`, `tests/orchestration/test_retry_request.py`, `tests/plans/test_resume.py`, headless Chromium run) |
| Created / Updated | 2026-12-15 / 2026-12-30 |
| Version | 1.8 |
| Related | [provider_auto_failover.md](../12_builtin_plugins/provider_auto_failover.md) (PAI-BIP-010), [goal_checks.md](../01_orchestration/dag_planner/goal_checks.md) ("try again"), [plan_persistence.md](../01_orchestration/execution_engine/plan_persistence.md) (resume), [execution_trace.md](execution_trace.md), [trace_diagnostics.md](trace_diagnostics.md), [tracing_architecture.md](tracing_architecture.md), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md) |
| Implementation references | `src/pai/api/admin/static/js/trace_overview_model.js`, `js/trace_latency_model.js`, `js/views/trace_overview.js`, `js/views/trace_latency.js`, `js/views/traces.js`, `css/traces.css`, `src/pai/observability/chain.py`, `GET /system/traces/{id}/chain` in `src/pai/api/routes/observability.py`, `tests/admin/admin_helpers.py::seed_overview_traces` |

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
  latency, time to first token, time between tokens, throughput, finish reason, prompt and response collapsed), the plan's tasks per planning round (stages, replans), and
  what the planner was shown (prompt id/version, capabilities offered, families left out, plan produced) plus the route
  decision and strategy.
- Every row opens its span in the existing tree; the tree and detail pane are unchanged ("Spans" tab).
- Include the linked traces (agent tool calls, an agent run the request started) so an agent run reads as one page.
- Show only what the trace stores (values were masked by the executors and redacted by the tracer when recorded).

### Non-Goals
- No change to the trace file format. (Version 1.2 adds exactly one span, `orchestrator.follow_up`, and a root trace for a
  resumed plan, which had none: section 4.2.)
- No re-reading of raw values from anywhere else; no "View complete" inside the overview (the span's detail pane has it).
- Merging a follow-up request (an answer, a correction, a "try again", a resume) into the overview of the request it
  continues: it is a request of its own with its own tool calls and cost, so it is listed as a link only (section 4.2).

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
  **Timing** (`src/pai/llm/timing.py`, attributes of the `llm.response` event): `ttft_ms` (until the first token, thinking
  included), `first_text_ms` (until the first token of the answer, only when the model thought first), `avg_token_ms`
  (average time between two tokens after the first), `tokens_per_second` (output tokens over the whole call, waiting
  included). The clock starts with the call, so retries count. On `openrouter`, `airouter` and `local` a call that wants a
  whole answer is read as a stream inside the provider (`_whole_answer`), so planner and selector calls are timed too; the
  provider's `timeout` still limits the whole call, a stream cut before its end is an error and is retried, and a server
  that answers with one JSON body still works. `openai`, `gemini` and `kimi` have the first-token figures only for streamed
  calls, else `tokens_per_second` alone. No figure is guessed: an answer that came in one piece has no `avg_token_ms`.
- **Provider chains** (PAI-BIP-010 auto mode): every `provider.chain` span, under the tool call it ran in (`tools[i].providers`)
  and as a flat `providers` list (`tool` = the capability, null when the chain ran outside every tool call). Built only from
  the span's stored attributes (`family`, `operation`, `order`, `pinned`, `tried[{provider, failure, message}]`,
  `skipped[{provider, state, detail}]`, `answered_by`, `stopped_on`, `total_ms`; see `ProviderChain.run` / `run_on` in
  `pai/common/provider.py`): one step per provider in `order`: `skipped` (readiness state such as `cooling_down` /
  `missing_key`, and its detail), `failed` (failure kind and message), `answered`, `stopped` (it answered with an error
  that does not fail over, e.g. `bad_request`) or `not tried` (after the one that answered, or the time budget ran out).
  Outcome `answered` / `stopped` / `none answered`. Totals: chains, failovers, skips, unanswered.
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
N · tool"); a parent is only listed as a button.

**Follow-up requests** (version 1.2). A request that continues an earlier one carries ONE `orchestrator.follow_up` span
(`pai.observability.chain.record_follow_up`) with `follow_up` (`FollowUpKind`: `answer`, `correction`, `retry`, `resume`),
`earlier_request_id` and, when there is one, `plan_id`; ids only, never text. Written by:
- `TaskOrchestrator.run` when the message is the answer to the question the previous turn asked (`chat.ask`), or the short
  correction after a failed run: `PendingQuestions.remember` / `remember_failure` now keep the asking request's id
  (`Pending.request_id`), and the link is written only when the pending entry was really used (`planning_goal != goal`; a
  long message after a failure is a new request and is not linked);
- `RetryFlow.turn` for every "try again" decision that names a failed plan (rerun, plan again, the explanation
  and the later "yes"): `RetryTurn.parent_request_id` = that plan record's request (`pai.plans.resume.request_id_of`:
  `extra.request_id`, else `goal_id`);
- `TaskOrchestrator.run_resume` (manual `POST /plans/{id}/resume` and auto-resume): a resumed plan used to run with NO trace at
  all (every span a no-op, no active trace); it now runs inside its own `orchestrator.resume` trace under the resume's
  request id, linked to the interrupted plan's request (ISS-0390).

`build_chain` reads the link both ways: `follows_up` (the earlier request named by this trace's span) and `followed_up_by`
(later traces whose span names this one: the store's traces that started at or after it, oldest first, at most
`MAX_FOLLOW_UP_SCAN` 200 of them, read from memory). Both are listed only (the page never merges them into the sections:
`LISTED_ONLY_RELATIONS` in the model), count toward `MAX_LINKED_TRACES`, and are one level deep (a follow-up's own
follow-ups are not followed). `LinkedTrace.follow_up` carries the kind; the button's tooltip shows it. The endpoint returns events, not a classified overview: classification stays
in one place (the JS model), so the Python side cannot drift from what the page shows.
Why a backend endpoint at all: the browser already receives a whole trace from `GET /system/traces/{id}` (not paged), but the
linked traces are other files; finding a parent run needs the store's trace list, and one bounded call is simpler than N.

### 4.3 View (`views/trace_overview.js`, `views/traces.js`)
"Overview | Spans" tabs under the stats strip; the choice is remembered (`localStorage pai.traces.view`), Overview by default.
The "plan versus what happened" table shows only in Spans. Long values (> 400 characters) start collapsed with their size;
prompts and responses always start collapsed and are built only when opened. JSON is pretty-printed with `pretty.jsonTree`.
No inline styles (admin CSP); classes in `css/traces.css`. Clicking a row (or Enter) switches to Spans, expands the span's
ancestors and selects it, in the linked trace when the row came from one. A provider chain is a dashed box inside its tool
card ("Providers web_search.search · answered by duckduckgo", then one numbered line per provider with its result and why);
clicking it opens the `provider.chain` span itself. Chains outside every tool call are listed at the top of Tool calls; the
totals strip gets a "Providers" chip (warning colour when a chain had no answer). Follow-up links appear with the other
linked-trace buttons ("answer to its question · 1a2b3c4d", "failed request this tries again · ...").

### 4.4 Latency chart (`trace_latency_model.js`, `views/trace_latency.js`)
The first section answers "where did the time go?" for one chat request (`orchestrator.run`; other traces do not have it).
The wait is cut into three parts that follow each other and add up to the whole:

| Part | From | To |
|---|---|---|
| Before planning | the request arrived | the planning model is called: devices, tool list, memory, choosing the tools (RAG, keywords, model), building the prompt |
| Planning | that call | the planner returned (corrections and checks included) |
| Execution | the plan is ready | the answer: tools, approvals, the result check, the reply; a later stage or a replan is inside it |

One bar shows the shares; clicking a part (in the bar or its named button) opens its steps on a time line of their own,
clicking it again closes it, and a step opens its span in the tree. A model step shows its first-token wait as the lighter
start of its bar, plus reasoning time and tokens; waiting for the user's approval is striped. Steps under 5 ms and time between
steps are one line ("Small steps and time between steps"), so a part always adds up; steps side by side are counted once. A
span the table `STEPS` does not know is looked through to its children, or shown under its own name when it has none.
Saving to memory happens after the answer and is listed apart. A request without a planning call (small talk) has no planning
part; one still running is measured up to its last event. `capability_selector.rag` and `capability_selector.keywords` are
spans of their own since this version; for an older trace the RAG time is the gap before the selector's model call.

### 4.5 How the tools were chosen, and reasoning
- **Selection steps** (`tool_selection_model.js`, `views/tool_selection.js`): `capability_selector.select` carries `steps`, one
  entry per chooser that ran (`by` rag | llm | keywords): `offered`, `ms`, `reason`, `confident` and, when it filtered, the ids it
  `kept` and `left_out` (`capability_retrieval.FilterStep`). One that could not tell passed every tool on: it says why and lists
  nothing. `always_offered` names the families shown for every request whatever a step chose. Shown under the planner row of the
  Overview and in the span's detail. Traces from before 1.8 have no `steps` and show nothing here.
- **Reasoning** (`llm/timing.py`, on every `llm.response`): `reasoning_ms` is the time from the first hidden-reasoning piece to
  the first piece of the answer; `reasoning_tokens` is the server's own count (`completion_tokens_details.reasoning_tokens`,
  Gemini `thoughts_token_count`). A server that sends the reasoning without a count (vLLM) gets an estimate, its share of the
  output by length, marked `reasoning_tokens_estimated` and shown as "about". A provider that reasons without sending it has
  tokens but no time. The reasoning text itself is never stored.

## 8. Implementation Status

Implemented (this change). Verified in headless Chromium against `tests/admin/serve_isolated.py` with
`seed_overview_traces` (a staged/replanned request with a denied step, a step awaiting approval, a timeout, memory and three
model calls, plus an agent run with a linked tool-call trace): all sections render, a row opens its span, a linked row opens
the linked trace, the parent run is listed, no console errors. Version 1.2 re-checked the same way with the seed's
`provider.chain` (one skipped, one failed over, one answered) and its "try again" follow-up: the chain renders under its tool
call, clicking it opens the span, the follow-up button is listed and opens a trace that lists the request it retries.

## 9. Testing and Validation

- `node --test tests/admin/js/trace_overview_model.test.mjs` (16): route/strategy, planner input (retrieval and full list,
  `plan_same_as_span`), tool rows (completed, denied, awaiting approval, timeout, failed, builtin output, replan scope), task
  groups (plan, stage, replan with renamed ids, not-run marker), LLM rows, memory reads/writes/quarantine, totals, linked agent
  tool call merged, parent not merged, empty input; provider chains (skipped / failed / answered / not tried, pinned, outside
  a tool call, stopped by a request error, malformed attributes) and follow-up links listed but not merged.
- `node --test tests/admin/js/trace_latency_model.test.mjs` (10): the parts add up, the steps of each part, overlapping tasks
  counted once, the approval wait, work after the answer left out, older traces, streamed reply timing, small talk, a running
  request, other traces. Looked at in headless Chromium with the timings of two real requests (1300 and 390 px, light, dark, HUD).
- `node --test tests/admin/js/tool_selection_model.test.mjs`, `tests/planning/test_capability_retrieval.py` (steps kept and left
  out), `tests/llm/test_call_timing.py` (reasoning time, counted and estimated tokens).
- `.venv/bin/python -m pytest tests/admin/test_trace_chain.py -q` (12): agent run -> tool calls, tool call -> parent run, request
  -> agent run and resumed run, missing linked traces skipped, no links, the bound, the route is admin only (401/403/200/404),
  the demo seed (with its follow-up); an answer linked both ways (ids only in the span), correction / retry / resume listed
  from the failed request and one level only, a malformed or dangling follow-up links nothing, the follow-up scan bound.
- `tests/orchestration/test_retry_request.py` (trace-link cases): a rerun, a replan, an explanation and its "yes" each record
  `retry` -> the failed request; an answer records `answer`, a short correction `correction`, a long message after a failure
  nothing. `tests/plans/test_resume.py`: a resume runs in its own `orchestrator.resume` trace linked (`resume`) to the
  interrupted request, and the interrupted request lists it.
- `tests/admin/browser/screenshots.mjs` checks the overview opens by default and that the Spans tab brings the tree back.

## 10. Known Limitations and Future Work

- While a running trace streams events, the overview is rebuilt on each refresh; an expanded prompt closes again.
- A value the tracer cut (`…[+N, full:REF]`) is shown cut; open the span for "View complete".
- An `llm.response` without its `llm.request` is not a model call in the tree (pre-existing `buildFlatTree` pairing), so it
  is not in the overview either; providers always write both.
- Request -> agent run links need the `agent.start` result to carry `agent_id` (it does today).
- Follow-up links: the open question lives in memory only (`PendingQuestions`), so an answer after a restart is not linked
  (it is not planned as an answer either). From the earlier request, a follow-up that started more than 200 traces later is
  not found (the follow-up still links back); the store keeps 500 traces in memory anyway. Traces written before 1.2 have no
  `orchestrator.follow_up` span.
- A provider chain whose attributes were cut by the tracer (a very long `tried` message) is shown as stored.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-15 | 1.0 | Initial document | Admin asked for one page instead of clicking through spans |
| 2026-12-15 | 1.2 | ISS-0357: provider chains (`provider.chain`, PAI-BIP-010) under each tool call: tried / skipped (state) / failed (kind) / answered / not tried, plus totals. TODO F: follow-up links (`orchestrator.follow_up`: answer, correction, retry, resume) both ways in `/system/traces/{id}/chain`, listed not merged; resumed plans traced (`orchestrator.resume`, ISS-0390). Proof: `node --test tests/admin/js/trace_overview_model.test.mjs` (16), `tests/admin/test_trace_chain.py` (12), the trace-link cases in `tests/orchestration/test_retry_request.py` and `tests/plans/test_resume.py`, headless Chromium on `seed_overview_traces` | ISS-0357; TODO.md F |
| 2026-12-15 | 1.1 | Fix ISS-0353: the chain route test installs its own tracer store (it read whatever process-wide tracer an earlier test left, `None` in the full CI run). Proof: `tests/admin` + `tests/server` in one process pass | CI "backend tests (main)" failed since #437 |
| 2026-12-29 | 1.3 | Trace tree (`trace_tree.js` `visibleRows`): collapsing a row hides its whole branch, not only its direct children; what was expanded inside comes back when it is opened again | ISS-0453 |
| 2026-12-29 | 1.4 | Quiet look: one box per row at every width (Route and planner sat beside the much taller Memory box, leaving a large empty area). Order: route, tasks and tools, model calls, memory | ISS-0456 |
| 2026-12-29 | 1.5 | Quiet look: the traces LIST always fits its page (fixed column shares, long goals and user ids cut with an ellipsis and shown in full in the tooltip; the User column is hidden between 761 and 1150 px) | ISS-0458 |
| 2026-12-29 | 1.6 | Model calls show time to first token, average time between tokens and throughput, in the Overview and the span detail; calls that are not streamed to the user are measured too (`tests/llm/test_call_timing.py`) | Owner request |
| 2026-12-30 | 1.7 | Latency chart (4.4): before planning, planning and execution in one bar, each opening its detailed steps; spans for the RAG and keyword steps of tool selection | Owner request |
| 2026-12-30 | 1.8 | The tools each selection step kept and left out; reasoning time and tokens of every model call (4.5); the span detail of a tool call shows its input and result again (ISS-0476) | Owner request |

## 12. References

[execution_trace.md](execution_trace.md) (trace API), [trace_diagnostics.md](trace_diagnostics.md) (`set_attribute_once`,
tool-result modes), `src/pai/agent/loop.py` (`call_id`), `src/pai/observability/views.py` (`task_result_view`).

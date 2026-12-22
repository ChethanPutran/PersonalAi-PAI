# Tracing conventions (spans, events, attributes)

One rule of thumb: **a trace is read by people and by code** (`pai.causal`, the admin Traces and Graph tabs, `/why`). A name
or key that means two things, or two names for one thing, breaks both. This page is the contract for new spans; the
"Known deviations" table says what is still legacy. `tests/observability/test_trace_conventions.py` enforces the parts
that can be checked mechanically: span names, and that no span uses a legacy key.

## 1. Span names

`<component>.<operation>`, lower snake case, dot separated. At most one `:<qualifier>` suffix, and only for the capability
the span is about.

| part | rule | examples |
|---|---|---|
| component | the manager/module doing the work, singular, snake case; sub-components with another dot | `orchestrator`, `planner`, `decomposer`, `router`, `task_runner`, `task`, `memory`, `executor.device`, `capability_selector` |
| operation | a verb (or verb_noun), what the span does, not how long it took | `create_task`, `resolve`, `select_device`, `execute_task`, `list_for_user`, `verify` |
| `:qualifier` | only the capability id (`dag.task:files.read`, `task_runner.run:web.search`) | never an id, user text, path or parameter value |

- Never put ids, user input or counts in a name: names are grouped and counted. Put them in attributes.
- One operation = one name. Do not add a second span with another name for the same work (the call stack already says who called it).
- A wrapper span and the span it wraps are fine if they carry different information (`task.create_initialized` wraps `task.create`).
- LLM and tool calls are not spans: they are events (`llm.request`/`llm.response`, `tool.result`) inside the span that made them.
- **Names the tooling depends on** (renaming one breaks the admin UI or the causal analyzer, change them together with their readers):
  `dag.execute`, `dag.task:<cap>`, `router.resolve`, `orchestrator.route`, `state.snapshot`, `decomposer.decompose`,
  `task.create`, `task.submit`, `task.execute`, `capability_selector.select`.

## 2. Attribute keys

Lower snake case. Same thing = same key everywhere.

### Identifiers (always the `_id` form)
| meaning | key | note |
|---|---|---|
| request / session / user | `request_id`, `session_id`, `user_id` | |
| plan and its step | `plan_id`, `plan_task_id` | a step of the plan, e.g. `task_1` |
| runtime task | `runtime_task_id` | the task object the task manager creates (uuid) |
| device | `device_id`, `source_device_id` | `source_device_id` = the device the request came from |
| plugin / executor | `plugin_id`, `executor_id` | never `plugin` / `executor` |
| capability | `capability` | always the capability id, never `cap`/`capability_id` |
| chosen / preferred | `chosen` (the picked `{device_id, executor_id}` target), `preferred_device_id` | |

`task_id` is **ambiguous legacy**: it is the plan step id on plan-level spans (`dag.*`, `task_runner.run`) and the runtime id on
`task.*` spans. New code uses `plan_task_id` or `runtime_task_id` (spans about a runtime task emit both `task_id` and
`runtime_task_id` today, so existing readers keep working).

### Measurements
| kind | rule | examples |
|---|---|---|
| duration | `<thing>_ms`, float milliseconds. The span's own duration is already on the event (`duration_ms`): add a duration attribute only for a sub-phase | `llm_ms`, `verify_ms`, `query_ms`, `lock_wait_ms` |
| count | `<thing>_count`, int | `task_count`, `result_count`, `candidate_count` |
| size | `<thing>_chars`, `<thing>_bytes`, `<thing>_tokens` | `prompt_length` is legacy for chars |
| ratio | `<thing>_pct` (0 to 100) | `retrieval_saved_pct` |
| list of ids | `<thing>_ids` | `retrieval_shown_ids`, `task_ids` |
| flag | positive, reads as a fact: `is_retry`, `has_where`, `valid` | no `not_*`, no `disable_*` |

### Content
- `parameters`, `result`, `output`, `error_detail`: always go through `observability.sensitive` (`mask_parameters`, `mask_result`, `error_view`). Never raw secrets, tokens or passwords.
- Long text is cut and stored by reference by the store (`full:<ref>`): do not truncate on your own except for previews (`[:300]`) of free text.
- **Big values several spans repeat** (a user's device list, the capability index, the plan, the model's answer): write them with `observability.tracer.set_attribute_once(span, key, value)`. The first span in a trace holds the value; an identical repeat gets `<key>_same_as_span` = that span's id. A span that only needs a subset (e.g. `orchestrator.execute_tools`) records ids, not a second copy of the views. `dag.execute.tasks` is always written in full (the causal tool and the admin UI read it).
- **Repeats are warned about.** A value of at least `tracing.warn_repeated_min_bytes` (default 1500; 0 = off; reloadable) that a span or LLM/tool event writes while ANOTHER span of the same trace already holds the identical value gets a `trace_warnings` entry (`code: repeated_value`, `key`, `bytes`, `first_seen_in: {span_id, span, key}`, `hint`); the root `trace.end` totals them (`repeated_value_count`, `repeated_bytes`); the log says so once per span/key; the admin Traces tab shows a "Repeated data" row and chip. Exact matches only, on what would be written (after redaction and cutting); only digests are kept, never values. A span's own start and end events are not a repeat. A repeat a reader depends on is declared with `observability.tracer.allow_repeat(span_name, key)` (`dag.execute.tasks` is). Fix a warning with `set_attribute_once` or by recording ids.
- Groups: a subsystem that owns many keys uses one prefix. Dot prefixes are for cross-cutting groups already in use (`guard.request.*`, `guard.response.*`, `prompt.*`); everything else uses an underscore prefix (`retrieval_*`). Do not mix both inside one group.

## 3. Status, failure, fallback

- **Failure** = `span.set_error("<ExceptionName>: <message>")` (or the `async with` re-raise). This is what makes a trace "failed" and what `/why` analyzes.
- **A handled fallback is not a failure.** Record it as an attribute (`fallback: "<reason>"`, `retrieval: "llm_failed"`), never `set_error`: a retry that worked must not mark the request failed.
- `status` (when present) is one of the task statuses (`completed`, `failed`, `skipped`, ...), `success` is a bool, do not invent a third word.

## 4. Linking spans (this is what makes arrows in the graph)

1. **Parent/child comes from the call stack.** A span created inside another is its child; keep the work inside the `async with`.
2. **Crossing an asyncio task boundary loses the parent** (`asyncio.create_task`, thread pools) unless the context is copied: use
   `contextvars.copy_context()` / `asyncio.create_task` inside the span, or pass nothing and the new spans become orphans at the root.
3. **Related work in different branches is linked by a shared id key**, not by hoping the tree has it. The runtime task is the example:
   `task.create` and `task.submit` are siblings, both carry `runtime_task_id`, and `pai.causal.schema.add_lifecycle_edges` draws the `LIFECYCLE` edge.
   If your span is about an entity that other spans also touch (a plan step, a runtime task, a transfer, a watch), emit its id under
   the canonical key above on EVERY span that touches it.
4. A plan step's dependencies are read from the `tasks` attribute of `dag.execute` (`depends_on`), nothing else needed.

5. **Side effects are marked on the span.** Work done only for its effect (publish an event, persist or store something) whose
   result nothing reads gets `side_effect=True` at the call site. It is a fact about the code, stable across runs. "Critical path" is
   NOT stored: it depends on the run, so the graph derives it. `pai.causal` also flags a span as a side effect when it is a child of
   one (`side_effect_by: parent`) or started after `trace.end` (`after_trace_end`, which also covers old traces), and the Graph tab
   dims these nodes, keeps them out of the time layers and offers a switch to hide them. Do not mark work the reply or a later step reads.

## 5. Checklist for a new span

- [ ] name is `<component>.<operation>` (test checks this)
- [ ] ids use the `_id` keys above; capability is `capability`
- [ ] durations `_ms`, counts `_count`, lists `_ids`
- [ ] payloads masked (`mask_parameters`, `mask_result`)
- [ ] failure uses `set_error`; a fallback is an attribute
- [ ] if other spans touch the same entity, they share its id key
- [ ] if nothing reads its result (publish, persist, store), `side_effect=True`; add it to `SIDE_EFFECT_SPANS` in the convention test
- [ ] if the admin UI or `pai.causal` reads it, add it to the list in section 1 and extend their tests

## 6. What is traced (coverage)

A trace starts where work starts: `orchestrator.run` (chat, voice), `orchestrator.command`, `orchestrator.execute_action`,
`scheduler.run` (one per scheduled firing) and `agent.run` (one per agent run). Work with no trace active records nothing.

**Work that outlives a request gets a lifecycle trace** (`Tracer.open_lifecycle` / `resume` / `close_lifecycle`, id from
`lifecycle_trace_id(kind, id)`): one trace per transfer, watch and terminal session, written from every request that touches it. The
trace ends with the entity (`completed` / `failed` / `cancelled`). Close it AFTER the last span of the closing call has ended.
**Managed servers** get one trace per state change (`managed_server.provision|start|stop|destroy|resume`), linked by `server_id`.

| Component | Spans |
|---|---|
| Confirmation gate | `task.confirm`: `outcome` (`pre_approved`, `grant` + `grant_id`, `approved`, `cancelled`, `waiting`), `wait_ms` (how long the person took), `tainted_inputs`. Only when the task needs confirmation. |
| LLM | `router.generate_request`, `router.generate`, `router.complete`, `router.stream_request` (streamed replies: `first_token_ms`, `chunk_count`, tokens, cost, `finish_reason` = `cancelled` when the consumer left early; recorded when the stream ends) |
| Agents | trace `agent.run`; spans `agent.model_call`, `agent.tool_call` (`call_id` is the id of the action's own trace), `agent.ask_user` (`wait_ms`, `outcome`) |
| Schedules | trace `scheduler.run` (`schedule_id`, `capability`, `approved`; status follows the run) |
| File transfer | trace `transfer.run`; spans `transfer.begin`, `finish_upload`, `complete`, `fail`, `cancel`. Chunks are counted (`chunk_count`), never spans. No paths. |
| Watches | trace `watch.run`; spans `watch.create`, `watch.stop`, `watch.sync_device`, `watch.event` (only state changes: finished, failed, lost, expired), `watch.notify`. Samples are counted (`report_count`). No process name or log path. |
| Terminal | trace `terminal.run`; spans `terminal.attach`, `terminal.ready`. Only SIZES and COUNTS of what flows (`input_bytes`, `output_bytes`); nothing typed or printed is ever recorded. |
| Event bus | `event_bus.handler` under the publishing span, only for handlers that failed, ran >= 250 ms, or whose event waited >= 1 s in the queue (a span per handler would be hundreds per request) |
| Managed servers | traces `managed_server.<op>`; spans `provider_start|stop|destroy`, `await_online`, `fail` (headline + code, never the provider's message: it can quote the command) |
| Notes | `notes.create|get|update|delete|list` (`storage`, sizes, counts; never title or body) |
| Documents | `document.format_read|write|create|text|tables` (format, file size), `document.search`, `document_index.search|replace_files|append_chunks|remove`, `document.load_pages`, `document.ocr`, `document.ocr_page` |
| Web search | `web_search.search` (`provider`, `kind`, `result_count`), `web_search.request`, `web_fetch.fetch` (`status_code`, `redirect_count`, `truncated`) |
| Maps | `maps.call` (`operation`), `maps.request` |
| Generation | `generation.request` (`provider`, `path`, `status_code`) |

**Outside services: the host, never the URL.** A URL carries the query and sometimes an API key. Use `observability.outbound.host_of`.
A 4xx/5xx marks the span failed.

**Tool output is governed by one setting, `tracing.tool_results`** (`observability.sensitive.configure_result_capture`; reloadable
from the admin Settings page): `hidden` (default, production) records no output content anywhere, only the descriptor (kind,
size, sha256); `declared` records outputs except those a manifest marks `sensitiveResult`; `full` records everything, including
file contents and clipboard text, and is **for development only** (refused when `app.environment` is production; `redact()` still
scrubs tokens and keys). The choke point is `mask_result`: use it for every output you put in a span. `tool.result` carries the
plugin's real output (written by `DeviceExecutor` / `BuiltinExecutor` / `ServerExecutor`); a device send acknowledgement is not a
`tool.result` for an `invoke`.

**Content never goes into a span** (parameters, prompts of private data, free text; tool output follows the setting above): not what a person typed or a terminal printed, not note text, document text or OCR text, not
file or log paths, not secrets. Sizes, counts, ids, kinds. Use `observability.decorators.traced(name, attrs=..., result=...)` for
a method: its two functions return only those, and a mistake in them never breaks the call.

Still not traced (add when touched): voice providers themselves (`voice.*` spans exist per turn), HTTP routes that never go
through the orchestrator (plugin install operations have their own operation records), notifications delivery.

## Known deviations (legacy, migrate when touched)

Renamed in the span attributes already (old traces on disk still have the old keys; readers of old traces must accept both):
`plugin` -> `plugin_id`, `executor` -> `executor_id`, `preferred_device` -> `preferred_device_id`, `chosen_device` -> `chosen`.
The test fails if a span uses a legacy key again.

Still open (measured on the 40 most recent traces of a running stack and in the source):

| legacy | canonical | where | status |
|---|---|---|---|
| `count`, `returned`, `store_size` | `<thing>_count` | `device_manager.list_devices`, `short_term.get_recent`, memory stores | open |
| `prompt_length`, `response_length` | `*_chars` | decomposer, router | open |
| `task_id` (two meanings) | `plan_task_id` / `runtime_task_id` | `dag.*`, `task_runner.run`, `task.*` | `runtime_task_id` added everywhere a runtime task is touched; `plan_task_id` still open |
| `plugin`, `device` in the router's decision record (`rejected[]`) and `call.plugin` in `tool.result` events | `plugin_id`, `device_id` | `router.resolve` decision, `log_tool_call` | NOT span attributes but data shapes read by `pai.causal` and the admin UI: rename together with their readers |
| `llm:<provider>:<model>`, `tool:<capability>` | event names, not spans | LLM / tool events | by design: events, not spans |

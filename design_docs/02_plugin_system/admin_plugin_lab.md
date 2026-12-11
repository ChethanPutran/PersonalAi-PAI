# Admin Plugin Lab (dev-only plugin inspector and tester)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-014 |
| Title | Plugin Lab: manifest viewer, manual capability test and LLM test in the admin Plugins tab |
| Module | [02 Plugin system](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-11 |
| Last Updated | 2026-12-11 |
| Version | 1.1 |
| Related Documents | [PAI-PLG-004](manifest_and_schema.md), [PAI-PLG-007](device_plugin_state.md), [PAI-ORCH-001](../01_orchestration/request_pipeline.md) |
| Related ADRs | none |
| Implementation References | `src/pai/api/routes/dev_plugins.py`, `src/pai/api/admin/plugin_lab_cases.py`, `src/pai/planning/goal_decomposer.py` (`only_capabilities`), `src/pai/config/models/admin.py` (`dev_tools`), `src/pai/api/admin/static/js/{plugin_lab.js,plugin_lab_model.js,views/plugins.js}`, `tests/admin/test_dev_plugin_lab.py`, `tests/admin/js/plugin_lab_model.test.mjs` |

## 2. Problem Statement

The admin Plugins tab lists the catalog and a per-device install table. To find out what a plugin really declares or whether
it works, a developer has to read `manifest.json` on disk, hand-craft `POST /system/actions/execute` calls, or phrase a chat
request and hope the planner picks the plugin. There is no place that shows the whole manifest readably, runs one capability
with a generated form, or shows what the planner does with a plain-language request for this plugin.

These are development tools. They run real capabilities, so they must not exist on a production server.

## 3. Goals and Non-Goals

### Goals
- Click a plugin row: see the complete manifest as formatted HTML (metadata, capabilities with parameter tables, risk and
  permission badges, output shape, changelog, dependencies) plus where it is installed and in what state.
- Run one capability with a form generated from its parameter schema, on one of the admin's own devices, and see status,
  duration, executor, output and a link to the trace.
- Ask the LLM to use the plugin: show the plan the planner produced, whether it picked the expected capability, and optionally run it.
- All of it only in a development server, enforced on the server.

### Non-Goals
- No editing or saving of manifests, no install/uninstall from the lab (the existing install routes stay as they are).
- No approving of confirmations (the person approves in the app, as everywhere else).
- Not available to non-admins, in production, or from chat, schedules and agents.
- No new capability and no new execution path.

## 4. Current Implementation

- `views/plugins.js` renders the catalog table; the "Details" button opens a small modal with the install list only.
- `GET /system/plugins` (`_collect_plugins`) returns catalog rows built from `PluginInfo`; the manifest itself is not returned.
- `PluginManager.get_manifest(plugin_id, version)` returns the parsed `PluginManifest`.
- `POST /system/actions/execute` runs a capability for any user id through `orchestrator.execute_action` (authorization, confirmation,
  audit unchanged) but has no schema check, no device-ownership check and no UI.
- `admin.test_capabilities` (and its `PAI_ADMIN_TEST_CAPABILITIES` env switch) is the existing "dev" switch for the device-free
  `admin.test.*` capabilities; the status bar shows `dev · test caps` from it.

## 5. Proposed Design

### Gate
`dev_tools_enabled(config)` is true only when BOTH hold: `config.app.environment == "development"` and `config.admin.dev_tools` is
true (default **false**; `PAI_ADMIN_DEV_TOOLS=1` also turns it on, like the test capabilities). Every Plugin Lab route depends on
`require_dev_tools`, which answers **404** (not 403: the feature does not exist) otherwise, and on `get_current_admin`. The admin
overview returns `dev_tools_enabled` so the UI knows whether to show the lab; hiding buttons is only cosmetic.

### Routes (`/api/v1/system/dev/plugins`, `pai.api.routes.dev_plugins`)

| Route | Purpose |
|---|---|
| `GET /{plugin_id}` | `info` (catalog row), `manifest` (full, JSON mode, by alias), `capabilities` digest, `installs` (every device row: owner-visible state, version, enabled, last error, reported permissions, whether the device is the caller's), `issues` (manifest problems found, empty when clean). Built-in plugins have no manifest: `manifest` is null and the digest comes from the capability registry. |
| `POST /{plugin_id}/invoke` | Run one capability: body `{capability, parameters, device_id?, timeout_seconds?}`. |
| `GET /runs`, `GET /runs/{run_id}` | The last 50 lab runs (memory only); one run, live (poll while `status` is `running`). |
| `POST /{plugin_id}/invoke/start`, `POST /runs/{run_id}/cancel` | Start a run in the background and return at once; cancel the task it started. |
| `GET/POST /{plugin_id}/cases`, `DELETE /cases/{case_id}`, `POST /{plugin_id}/cases/run` | Saved LLM test cases and their re-run. |
| `POST /ask` | LLM test: body `{prompt, plugin_id?, restrict, plan_only, expected_capability?}`. |

### Manual invoke
1. The capability must belong to the plugin (`404`/`400` otherwise); the parameters are checked against the manifest schema with
   `jsonschema` (`422` with the issue list), so a typo is caught before a device sees it.
2. `device_id`, when given, must be the caller's own device (`_owned_device`: someone else's = "not found").
3. It runs through `orchestrator.execute_action(user_id=<admin>, request_id=devlab-<uuid>)`: the SAME authorization, remote-access
   switches (`source_device_id` is not sent, so it counts as "from outside": the device's remote-invoke switch applies), consent
   and audit as any run. The lab adds no bypass.
4. The call is bounded (`timeout_seconds`, default 60, max 300). A capability that asks for confirmation keeps waiting for the
   person; on timeout the response says `waiting` and names the task so the person can approve it in the app. The lab never calls
   `/tasks/{id}/confirm`.
5. The result carries `status`, `duration_ms`, `executor_id`, `device_id`, `task_id`, the output, the error and the `trace_id`
   (`request_id`), plus warnings: a `completed` result in under 5 ms with no `executor_id` is flagged "probably did not run anything".
6. Each run is appended to a bounded in-memory history and to the admin audit trail (`plugin_lab_invoke`, no parameter values).

### LLM test
- `plan_only=true` calls `planner.create_plan` and returns the plan (`plan_view`), with the verifier outcome and no execution.
  `plan_only=false` runs the normal `orchestrator.run` (same model, same cost tracking attributed to the admin).
- `restrict=true` is a **real filter**: the planning context carries `only_capabilities` (the plugin's capability ids), and
  `GoalDecomposer.decompose` keeps only those (plus `chat.reply` / `chat.ask`) in the set it shows the planner AND validates the
  plan against. A plan that names anything else is rejected like any unknown capability and re-planned; the other plugins' schemas
  never reach the model. The key only ever narrows what the planner may use. The verdict still lists `capabilities_used`,
  `outside_plugin` and, if `expected_capability` was given, `matched_expected`; with `restrict=false` it measures whether the
  planner picks this plugin unaided.
- The response always carries the plan, per-task capabilities and parameters, and (for a real run) the reply and `trace_id`.

### Live progress for long runs
`POST /{plugin_id}/invoke/start` registers a run (`run_id`, status `running`) and returns at once; a background task calls
`execute_action` and a watcher copies the run's task from the task store into `run.live` twice a second: `task_status`,
`device_id`, `executor_id`, `progress`, `elapsed_s` and `waiting_for_approval` (so "asks first" is visible while the person decides
in the app). The UI polls `GET /runs/{run_id}` every 700 ms until the status is no longer `running`. `POST /runs/{run_id}/cancel`
cancels that task through `TaskManager.cancel` (admin's own task, audited). The blocking `POST /{plugin_id}/invoke` is kept and
shares the same code. A capability that marks its result `sensitiveResult` shows no result in either route (history never held it).

### "Why did this fail?"
A run that ends `failed`, `waiting` or `cancelled` shows the button. It calls the existing
`GET /system/traces/{trace_id}/diagnose` (deterministic, no model call; `trace_id` is the run's `devlab-*` request id) and renders
the headline, confidence, hint, evidence, path and alternatives, with a link to the complete graph. No trace (a request refused
before it started) is reported as such, not as an error.

### Saved test cases
`CaseStore` (`plugin_lab_cases.py`) keeps `{id, plugin_id, name, prompt, expected_capability, restrict, last_result}` in
`<admin.history_dir>/plugin_lab_cases.json` (atomic write, at most 200 cases, prompt at most 2000 characters; the history pruner
only touches `*.jsonl`). `POST /{plugin_id}/cases/run` plans each selected case (plan only, nothing executes; at most 20 per call,
one model call each, sequential) and stores a small verdict on it (no plan, no reply). A case **passes** when the planner chose the
expected capability (with none expected: any capability of the plugin) and nothing outside the plugin besides `chat.*`
(`judge`). Re-run them after editing a manifest description: it is a regression check on how well the planner picks the plugin.
The Ask AI tab has "Save as test case", the Cases tab lists, runs one or all, adds and deletes.

### UI (admin console)
- `views/plugins.js`: when `dev_tools_enabled`, a row click opens the Plugin Lab drawer; otherwise the old modal remains.
- `plugin_lab_model.js` (pure, node-tested): turns the manifest into a view model (metadata rows, capability cards, parameter
  tables, badges, issue list), builds a default parameter object from a schema, and summarises a run (chips, warnings).
- `plugin_lab.js` (DOM): tabs Overview, Manifest, Capabilities, Devices, Test, Ask AI. The Manifest tab is structured HTML with a
  "Raw JSON" toggle, search and copy. The Test tab generates the form from the schema, with a raw-JSON fallback.
- Styles in `views.css` (`.plab-*`), using the existing tokens (dark and light).

### Security
- Dev gate (above) fails closed; admin only; the caller's own devices only; no approval from the tool; secrets: manifests
  contain none, `sensitive` parameters are masked in the form and in run history, results marked `sensitiveResult` are not stored
  in history.
- Parameter values are never written to the audit trail; the trace has them as for any run.

## 6. Design Alternatives

| Alternative | Decision |
|---|---|
| Hide the UI only | Rejected: the routes would still run capabilities in production. |
| Reuse `/system/actions/execute` | Rejected: no schema check, no device-ownership check, no timeout. The lab calls the same orchestrator method behind a stricter wrapper. |
| Gate on `environment` alone | Rejected: a staging box set to "development" would expose it. A second explicit switch (`admin.dev_tools`) is required. |
| Hard filter of the planner to one plugin | Done in 1.1 (`only_capabilities`). Version 1.0 used a hint line in the goal plus a measured verdict. |
| Persist run history | Rejected: dev aid, memory only. Saved cases ARE persisted (a small JSON file): they are meant to be kept. |
| Server-sent events for progress | Rejected: polling a 0.5 s snapshot is enough for a dev tool and needs no new stream or auth path. |

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Config switch `admin.dev_tools`, gate dependency, overview flag | Done | `config/models/admin.py`, `routes/dev_plugins.py` |
| 2 | `GET /{plugin_id}` detail | Done | `routes/dev_plugins.py` |
| 3 | Manifest viewer UI | Done | `plugin_lab.js`, `plugin_lab_model.js` |
| 4 | `POST /invoke`, `GET /runs`, Test tab | Done | same |
| 5 | `POST /ask`, Ask AI tab | Done | same |
| 6 | Tests, design record | Done | `tests/admin/test_dev_plugin_lab.py`, `tests/admin/js/plugin_lab_model.test.mjs` |
| 7 | Real planner filter (`only_capabilities`) | Done (1.1) | `goal_decomposer.py`, `tests/planning/test_decomposer_only_capabilities.py` |
| 8 | Background run with live progress and cancel | Done (1.1) | `dev_plugins.py` (`_drive`, `_watch`) |
| 9 | Why-did-this-fail link | Done (1.1) | `plugin_lab.js` (`whyBlock`) |
| 10 | Saved test cases and re-run | Done (1.1) | `plugin_lab_cases.py`, Cases tab |

## 8. Implementation Status

Implemented (1.1 included). Not verified against a live LLM or a real device (tests use the real app with the orchestrator calls replaced where a
model or device would be needed); the UI was checked by node unit tests of the model and by opening every tab of the lab in headless Chrome against an isolated dev server (screenshots reviewed once; the run, history and Ask AI buttons were not clicked).

## 9. Testing and Validation

- `.venv/bin/python -m pytest tests/admin/test_dev_plugin_lab.py -q`: 404 when the switch is off or the environment is not
  development; admin only; detail returns the full manifest and installs; invoke rejects a foreign capability, bad parameters and
  someone else's device, and passes the right arguments to `execute_action`; ask reports used / outside / matched capabilities.
- `node --test tests/admin/js/plugin_lab_model.test.mjs` (also run by `tests/admin/test_js_units.py`).

## 10. Known Limitations and Future Work

- The filter narrows the planner's view; plans are still verified against the full registry afterwards (an `only_capabilities` run cannot reach more than a normal run would).
- Run history is lost on restart and is per process.
- Progress is the task's status and `progress` field, polled; a capability that reports no progress shows only its state and elapsed time. The watcher matches the run's task by user, capability and start time, so two lab runs of the same capability at once can show each other's task.
- Saved cases are shared by every admin of the server (one file, no owner).
- The lab runs as the admin's own account: it cannot test another user's plugin state.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial design and implementation | Developer request: inspect and test plugins from the admin panel, dev only |
| 2026-12-11 | 1.1 | Real planner filter, live progress and cancel, why-did-this-fail link, saved test cases | Follow-ups listed in 1.0 "Known Limitations and Future Work" |

## 12. References

- [Manifest and schema](manifest_and_schema.md), [Device plugin state](device_plugin_state.md)
- `src/pai/orchestration/orchestrator.py` (`execute_action`, `run`), `src/pai/api/routes/system.py` (`/actions/execute`)

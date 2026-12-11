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
| Version | 1.0 |
| Related Documents | [PAI-PLG-004](manifest_and_schema.md), [PAI-PLG-007](device_plugin_state.md), [PAI-ORCH-001](../01_orchestration/request_pipeline.md) |
| Related ADRs | none |
| Implementation References | `src/pai/api/routes/dev_plugins.py`, `src/pai/config/models/admin.py` (`dev_tools`), `src/pai/api/admin/static/js/{plugin_lab.js,plugin_lab_model.js,views/plugins.js}`, `tests/admin/test_dev_plugin_lab.py`, `tests/admin/js/plugin_lab_model.test.mjs` |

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
| `GET /runs` | The last 50 lab runs of this admin (memory only). |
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
- `restrict=true` appends one developer line to the goal naming the plugin's capabilities. It is a hint to the planner, not a
  filter: the response lists `capabilities_used`, `outside_plugin` (used but not in the plugin) and, if `expected_capability` was
  given, `matched_expected`. That keeps the check honest: it measures what the planner chose.
- The response always carries the plan, per-task capabilities and parameters, and (for a real run) the reply and `trace_id`.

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
| Hard filter of the planner to one plugin | Rejected for now: needs planner changes; a hint plus a measured verdict answers "does the planner pick my plugin?". |
| Persist run history | Rejected: dev aid, memory only. |

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Config switch `admin.dev_tools`, gate dependency, overview flag | Done | `config/models/admin.py`, `routes/dev_plugins.py` |
| 2 | `GET /{plugin_id}` detail | Done | `routes/dev_plugins.py` |
| 3 | Manifest viewer UI | Done | `plugin_lab.js`, `plugin_lab_model.js` |
| 4 | `POST /invoke`, `GET /runs`, Test tab | Done | same |
| 5 | `POST /ask`, Ask AI tab | Done | same |
| 6 | Tests, design record | Done | `tests/admin/test_dev_plugin_lab.py`, `tests/admin/js/plugin_lab_model.test.mjs` |

## 8. Implementation Status

Implemented. Not verified against a live LLM or a real device (tests use the real app with the orchestrator calls replaced where a
model or device would be needed); the UI was checked by node unit tests of the model and by opening every tab of the lab in headless Chrome against an isolated dev server (screenshots reviewed once; the run, history and Ask AI buttons were not clicked).

## 9. Testing and Validation

- `.venv/bin/python -m pytest tests/admin/test_dev_plugin_lab.py -q`: 404 when the switch is off or the environment is not
  development; admin only; detail returns the full manifest and installs; invoke rejects a foreign capability, bad parameters and
  someone else's device, and passes the right arguments to `execute_action`; ask reports used / outside / matched capabilities.
- `node --test tests/admin/js/plugin_lab_model.test.mjs` (also run by `tests/admin/test_js_units.py`).

## 10. Known Limitations and Future Work

- `restrict` is a hint, not a filter.
- Run history is lost on restart and is per process.
- No live progress for a long capability (the call returns when it ends or times out).
- The lab runs as the admin's own account: it cannot test another user's plugin state.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial design and implementation | Developer request: inspect and test plugins from the admin panel, dev only |

## 12. References

- [Manifest and schema](manifest_and_schema.md), [Device plugin state](device_plugin_state.md)
- `src/pai/orchestration/orchestrator.py` (`execute_action`, `run`), `src/pai/api/routes/system.py` (`/actions/execute`)

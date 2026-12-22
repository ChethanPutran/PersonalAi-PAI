# pai-causal: the causal graph engine as a standalone package

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-012 |
| Title | pai-causal: causal graph builder and root-cause analyzer as an installable package with a pluggable span schema and rule list |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-causal/tests`, `tests/causal`) |
| Created / Updated | 2026-12-22 / 2026-12-22 |
| Version | 1.0 |
| Related | [failure_analysis.md](failure_analysis.md) (PAI-OBS-003), [pai_trace_package.md](pai_trace_package.md) (PAI-OBS-011), [execution_trace.md](execution_trace.md) (PAI-OBS-002) |
| Implementation references | `packages/pai-causal/` (`pyproject.toml`, `README.md`, `src/pai_causal/`, `tests/`), `src/pai/causal/{schema,analyzer,compare,patterns,proposals,replay}.py` |

## 2. Problem Statement

`pai.causal` imported nothing from PAI and used only the standard library, but it was written for PAI's span vocabulary:
`dag.task:` tasks, `dag.execute` plan, `router.resolve` / `orchestrator.route` / `device_selector` decisions,
`orchestrator.replan`, `task.create|submit|execute` lifecycle, PAI-worded messages and PAI-only rules. Another project
writing traces with `pai-trace` could not use it (ISS-0397).

## 3. Goals and Non-Goals

### Goals
- One installable package, `pai-causal` (import `pai_causal`), depending only on `pai-trace` (its trace format) and the
  standard library.
- What the builder reads is a `TraceSchema` with a documented default another project can follow by naming its spans
  that way; what the analyzer looks for is a `RuleSet` of rule functions.
- PAI keeps behaving exactly as before (same graphs, codes, wording, confidence; `tests/causal` unchanged except import
  paths of the moved modules) and keeps its public API (`from pai.causal import diagnose, build_graph, ...`).

### Non-Goals
- Publishing to PyPI (install from the repository path or git, see the package README).
- Making the router replay (`replay.py`) or PAI's fix proposals generic: they are about PAI's router record and PAI's app.
- Replaying a planner (see PAI-OBS-003).

## 4. Current Implementation

### 4.1 What moved (`git mv`, history kept)
`models`, `graph`, `builder`, `analyzer`, `patterns`, `view` from `src/pai/causal/` to `packages/pai-causal/src/pai_causal/`.
New in the package: `schema.py` (`TraceSchema`, `BuildContext`, `EdgeHook`, `DEFAULT_SCHEMA`), `compare.py` (generic
part), `proposals.py` (`Proposal`, `Record`, `Outcome`, `Ledger`).

### 4.2 The engine (`pai_causal`)
| Piece | Generic form |
|---|---|
| Builder | `GraphBuilder(schema)` / `build_graph(events, schema)`: TRIGGERED from the call stack, task nodes (`task:<id>`, retries `#n`) from `schema.task_prefixes` + `task_id_attribute`, skipped tasks and DEPENDS_ON from the `plan_span`'s task list, CONSUMED from `inputs_attribute`, REPLACED_BY from `replan_span`, decision / state kinds, point events, side-effect flags; then the schema's `edge_hooks` (`(graph, BuildContext) -> None`) add application edges. Reads pai-trace `EventKind` names; accepts `TraceEvent` objects or dicts; `load_events(path)` reads a JSONL file (pai-trace's store has no standalone reader, so it stays here). |
| Graph | `CausalGraph.schema` keeps the vocabulary it was built with, so helpers read the capability, device and state attributes through it. |
| Analyzer | `diagnose(graph, failure_id, *, annotate, rules)`: failure origins, data ancestors, verified paths, ranking (verified > circumstantial, upstream first), confidence; `RuleSet(failure, upstream, temporal)`; `error_text_rule(patterns, messages)` and `make_cause(..., messages)`; `DEFAULT_RULES` = error text with generic wording; public helpers `data_ancestors`, `verified_path`, `snapshot_of`, `subtree`, `capability_of`, `device_of`, `attempts_of`. |
| Compare | `compare(good, bad, differs=...)`: each differ's changes, then task outcome changes; default differ compares the snapshot's top-level keys. |
| Patterns | `analyze_traces(graphs, min_repeat, rules=, version_of=)`. |
| Proposals | `Proposal`, `Ledger(max_records, clock, rules)`; no `propose` (which fix answers which cause is application knowledge). |
| View | `graph_view`, `diagnosis_view` (bounded JSON). |

### 4.3 Default schema
Tasks: span name `task:*`, `task_id`, `capability`, `device_id`, `result`, `inputs: [{from_task}]`. Plan: `plan` with
`tasks: [{id, capability, depends_on}]`. Decisions: `decision.*`. State: `state.snapshot` with `snapshot`. Replan:
`replan` with `failed_steps` / `replacement_steps`. Side effect: `side_effect: true`. Worked example (a build pipeline
recorded with pai-trace) in `packages/pai-causal/README.md`, run as a test.

### 4.4 PAI side (`src/pai/causal/`)
- `schema.py`: `PAI_SCHEMA` (`dag.task:`, `dag.execute`, `router.resolve` / `orchestrator.route` / `device_selector`,
  `state.snapshot`, `orchestrator.replan`), the `add_lifecycle_edges` hook (`task.create` -> `task.submit` /
  `task.execute`, same `runtime_task_id`), `GraphBuilder` (defaults to `PAI_SCHEMA`), `build_graph`, `build_graph_from_file`.
- `analyzer.py`: `MESSAGES`, `ERROR_PATTERNS`, `REJECTION_PATTERNS`, the rules (`rule_error_text`, `rule_router_rejections`,
  `rule_device_state`, `rule_reference_error`, `rule_instant_upstream` with `INSTANT_EXEMPT`), `PAI_RULES`, `diagnose`.
- `compare.py`: PAI's snapshot differ (runtime and prompt versions, devices, plugins) and routing differ.
- `patterns.py`: `analyze_traces` with `PAI_RULES` and the plugin version from the router's record.
- `proposals.py`: `propose` (PAI's screens, routes and switches), `Ledger` with `PAI_RULES`, `LEDGER`.
- `replay.py`: unchanged apart from imports (router probes).
- `__init__.py` re-exports the same names as before (engine types come straight from `pai_causal`). Callers that used
  moved submodules import them from `pai_causal` directly: `pai_causal.view` (admin AI tools, observability routes) and
  `pai_causal.graph`.

### 4.5 Build and tooling
Same as pai-trace: uv workspace member, backend dependency, `uv.lock`; pytest `pythonpath`; CI installs
`./packages/pai-causal` wherever it installs the backend (tests and its cache key, code-standards, versions,
plugin-manifests, release-plugin); `docker/Dockerfile.backend`; ruff (src + tests), format-new, mypy, bandit;
`scripts/run_tests_parallel.py` `EXTRA_TEST_DIRS`.

## 8. Implementation Status

Implemented on branch `refactor/pai-causal-package`.

## 9. Testing and Validation

- `.venv/bin/python -m pytest packages/pai-causal/tests -q`: a pipeline trace recorded with pai-trace under
  `DEFAULT_SCHEMA` (task / plan / decision / state / lineage nodes and edges, diagnosis from the error text, skipped
  step explained by its dependency, unknown and nothing-failed cases), pluggable rules and their ranking, a custom schema
  with an edge hook, replan edges, a JSONL file with a cut-off line, compare / patterns / ledger / view, and the guards:
  no module imports `pai` / `pai_device` / `pai_update` (AST check and clean subprocess import) and nothing outside the
  standard library and `pai_trace` is imported.
- `.venv/bin/python -m pytest tests/causal -q`: PAI's behaviour unchanged (only import lines of moved modules changed).

## 10. Known Limitations and Future Work

- Task node ids are always `task:<id>` and the root is `root`, whatever the schema (PAI's API and tests rely on them).
- `PatternReport.rate_by_plugin_version` keeps its PAI name; it holds whatever `version_of` returns.
- The default error-text patterns are the ones PAI's components produce; another project will usually add its own.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-22 | 1.0 | Initial document | Owner wants the causal analysis in other projects (ISS-0397) |

## 12. References

`packages/pai-causal/README.md`, `src/pai/causal/README.md`, `packages/pai-trace/README.md`.

# pai.causal — causal execution graph (Steps 1 and 3)

Turns one stored request trace (`data/traces/<day>/<trace_id>.jsonl`) into a graph that can be searched for causes.
Offline and read-only: nothing here runs on the request path.

**Engine and PAI side.** The generic engine (models, graph, builder, analyzer core, compare, patterns, proposal ledger,
views) is the standalone package `packages/pai-causal` (import `pai_causal`, see its README and design PAI-OBS-012). This
package wires it with what only PAI knows: `schema.py` (`PAI_SCHEMA`: `dag.task:` tasks, `dag.execute` plan,
`router.resolve` / `orchestrator.route` / `device_selector` decisions, `state.snapshot`, `orchestrator.replan`, and the
`task.create` -> `task.submit|execute` LIFECYCLE hook), `analyzer.py` (PAI's messages and rules, `PAI_RULES`), `compare.py`
(snapshot and routing differs), `patterns.py` (plugin version from the router record), `proposals.py` (`propose`, `LEDGER`)
and `replay.py`. `from pai.causal import ...` keeps the same names as before.

```python
from pai.causal import build_graph_from_file, EdgeType

g = build_graph_from_file("data/traces/2026-12-08/<request_id>.jsonl")
for failure in g.failures():
    print(failure.id, failure.error, [n.id for n in g.ancestors(failure.id)])  # possible causes, nearest first
```

- **Edges point cause -> effect**, so the ancestors of a failure are its candidate causes.
- Nodes: `goal` (trace root), `task` (`dag.task:*` spans, retries are `task:<id>#2`), `decision` (`router.resolve`,
  `orchestrator.route`), `operation` (other spans, LLM calls), `observation` (tool results, error events).
  Planned tasks that never ran are `skipped` with the reason.
- Edges: `TRIGGERED` (call stack), `DEPENDS_ON` (`TaskSpec.depends_on`, dependency -> dependent), `PRODUCED` (span -> its
  observation), `REPLACED_BY` (a step a replan replaced -> the step it ran instead, from the `orchestrator.replan` span's `failed_steps` / `replacement_steps`; the failed node also gets `attributes.replaced_by`). `LIFECYCLE` (task.create -> task.submit/execute of the same `runtime_task_id`: creating and running a runtime task are sibling branches of the call tree). Every edge has an `evidence` level (`temporal | verified_dependency | hypothesis | verified_causal`);
  Step 1 only creates `verified_dependency` edges. Time order alone is never recorded as a cause.
- Not yet (needs new events from the runtime, Step 2): routing alternatives, data lineage (`CONSUMED`), device/state
  snapshots (`EXECUTED_ON`, `state` nodes). Root-cause ranking is Step 3.

Tests: `.venv/bin/python -m pytest tests/causal packages/pai-causal/tests -q`.

## Root-cause analyzer (Step 3, `analyzer.py`)

```python
from pai.causal import diagnose

d = diagnose(g)  # the failure nearest the root; diagnose(g, "task:t3") for a specific one (or a skipped one)
d.root_cause.code, d.confidence, d.summary, d.evidence, d.alternatives
```

Deterministic, no model (ranking and confidence in `pai_causal.analyzer`; PAI's rules in `analyzer.py` here, `PAI_RULES`). Anomaly rules, one small function each: the step's own error (`rule_error_text`), a step someone declined or stopped (`rule_stopped`), what the router
recorded when it found no target (`rule_router_rejections`: permission not allowed, not installed, incompatible, none),
device state in the snapshot (`rule_device_state`: offline, remote use off), task-reference failures
(`rule_reference_error`), an upstream device step that finished in under 5 ms (`rule_instant_upstream`), retries (added
to the evidence). Candidates are searched on the failure and its abnormal ancestors over `DEPENDS_ON` / `CONSUMED`; one
with no verified path to the failure is only **temporal** and is never reported as the cause.

| confidence | meaning |
|---|---|
| high | one verified candidate, or a chain of them (the earliest explains the rest) |
| medium | competing verified candidates on branches that do not lead to each other, or a single circumstantial one (state only) |
| low | only temporal evidence: `root_cause` is None, the earlier problems are listed as alternatives |
| unknown | nothing explains it: `root_cause` is None, the raw error is the evidence |

`diagnose(g, annotate=True)` adds a `FAILED_BECAUSE` edge with evidence `hypothesis` (only a replay, Step 5, may upgrade it).
Codes and wording mirror `pai.plugins.operations.describe_failure` but are copied: the analysis stays free of the runtime.

`compare(good, bad)` lists what changed between two runs (runtime and prompt versions, device status and switches, what the
router offered or left out, task outcomes). `analyze_traces(graphs)` finds repeated causes per device and capability and the
failure rate per capability, device and plugin version.

Tests: `tests/causal/test_analyzer.py` (traces are built the way the runtime writes them; real redacted traces are still to be added).

## Surfaces (Step 4)
- `GET /system/traces/{id}/graph` and `GET /system/traces/{id}/diagnose[?failure_id=]` (admin only, like the rest of `/system/traces`).
  Graph size is bounded (`pai_causal.view`: 400 nodes, 1200 edges, long strings cut, big attribute dicts reduced to key names; `truncated`
  says so). Both read the stored trace, whose values are already redacted.
- `/why [request id]` (slash command, builtin `request.diagnose`): the caller's OWN requests only (latest failed one by default;
  another user's id is "I can't find that request"; admins get no exception here). Only the cause, hint, confidence and a few
  evidence lines are returned, not the graph.
- Admin Traces view: **Why did this fail?** button on failed traces (`js/diagnosis.js`).
- Retention: graphs are built on demand and never cached or stored; they live as long as the trace (`tracing.retention_days`, default 7 days of trace files).
- Not built: the Flutter screen for one's own failed requests and the optional LLM explainer (see TODO).

## Replay and counterfactuals (Step 5, `replay.py`)
Offline and read-only, on the router's recorded decisions (`router.resolve` -> `decision`: ranked candidates + every
device/plugin pair left out with its reason; offline devices are now recorded there too).
- `Probe("grant_permission" | "device_online" | "install_plugin", device, plugin=None)` changes one thing in a copy of the
  recorded state; `probe_routing(graph, probes)` says whether the outcome flips from "no target" to "routed".
- `verify_cause(graph, diagnosis)` lifts exactly the rejection the diagnosis blames. If the outcome flips, its `FAILED_BECAUSE`
  edge becomes `verified_causal` (the only way an edge gets that level); otherwise it stays a hypothesis.
- `replay_routing(graph)` re-derives each recorded outcome from its own record and reports where it differs from the run.
- Nothing is executed: no capability, no model call, no connection, no memory or trace write. Capabilities with side effects
  (`SIDE_EFFECT_PREFIXES`) are marked `described_only`. Admin only: `GET /system/traces/{id}/replay?probe=kind:device[:plugin]`.
- Not done: replaying the PLANNER (needs the capability catalog shown to it and a model call, which is neither free nor
  deterministic) and recording the planner's request/response refs and resolved model/route; see TODO.

## Proposed fixes (Step 6, `proposals.py`)
`propose(graph, diagnosis)` turns a verified or circumstantial cause into steps the USER takes (allow a permission, bring a
device online, install and enable a plugin, update the app, turn on remote use, allow a folder, or "run it on <other device>"
from the router's own candidates). **Nothing is executed**: a proposal is text plus where the owner does it (an app screen)
and the REST route behind it, for reference only. `needs` names the owner's per-device switch or the approval it depends on
(remote install, remote use, "you approve the install"); `auto_executable` is always False (tested). `low` and `unknown`
diagnoses get no proposal. `/why` shows them ("nothing is changed for you"); the admin `/diagnose` includes them.
`Ledger` (`LEDGER`, in memory, 500 records, not persisted) remembers which proposals `/why` showed and `evaluate(graphs)`
says per proposal whether the same cause came back on a later run of that capability (`stopped | recurred | no later runs`);
admin `GET /system/traces/proposals`. Nothing reports acceptance yet (`mark_accepted` exists for a screen that knows).

## Versions
Step 1 graph builder, Step 2 runtime records (`decision`, `state.snapshot`), Step 3 analyzer, compare and patterns, Step 4 API,
`/why` and admin button, Step 5 replay and counterfactuals, Step 6 proposals. Run `.venv/bin/python -m pytest tests/causal -q`.

**Side effects.** `attributes.side_effect` / `side_effect_by` (`marked` | `parent` | `after_trace_end`) flag work whose result nothing reads (publish, persist, store). The builder sets them; the admin Graph tab dims them, leaves them out of the time layers and can hide them.

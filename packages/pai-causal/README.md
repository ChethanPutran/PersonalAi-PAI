# pai-causal

Turn one stored request trace into a **causal graph** and say, deterministically, **why it failed**. No model call, nothing
executed, offline and read-only. It reads traces in the format [pai-trace](../pai-trace/README.md) writes (one JSONL file
per request, `TraceEvent` per line) and imports nothing else: the engine is standard library only, its one dependency is
`pai-trace`.

```python
from pai_causal import build_graph_from_file, diagnose

g = build_graph_from_file("data/traces/2026-12-22/<trace_id>.jsonl")
d = diagnose(g)
print(d.root_cause.code if d.root_cause else None, d.confidence, d.summary)
```

## Install

From a checkout of this repository (it is not on PyPI):

```bash
uv add --editable /path/to/PersonalAi-PAI/packages/pai-trace /path/to/PersonalAi-PAI/packages/pai-causal
# or from git
uv add "pai-causal @ git+https://github.com/<owner>/<repo>#subdirectory=packages/pai-causal"
```

## The graph

- Edges point **cause -> effect**, so the ancestors of a failure are its candidate causes.
- Nodes: `goal` (the trace root, id `root`), `task` (a task span, id `task:<task id>`; a retry is `task:<id>#2`),
  `decision`, `state`, `operation` (any other span, LLM responses), `observation` (tool results, error events).
  Planned tasks that never ran are `skipped`, with the dependency that failed.
- Edges: `TRIGGERED` (call stack), `DEPENDS_ON` (the plan's `depends_on`), `CONSUMED` (a task read another's output),
  `PRODUCED` (span -> its observation), `REPLACED_BY` (replan: failed step -> its replacement), `FAILED_BECAUSE`
  (analyzer output). Every edge carries an `evidence` level (`temporal | verified_dependency | hypothesis |
  verified_causal`); time order alone is never recorded as a cause.
- Side effects: spans marked `side_effect=True`, their children and spans that start after the trace ended get
  `attributes.side_effect` / `side_effect_by` (nothing reads their result).

## The default schema: name your spans like this

`DEFAULT_SCHEMA` (a `TraceSchema`) is the convention. Follow it and nothing has to be configured:

| What | Span name | Attributes |
|---|---|---|
| a task (one planned step) | starts with `task:` (e.g. `task:git.clone`) | `task_id` (same id twice = a retry), `capability` (what it does), `device_id` (where it ran; may also sit on a span under it), `result` (`{"success": false, "error": ...}` marks it failed), `inputs` (`[{"from_task": "<task id>"}]` = it read that task's output) |
| the plan | `plan` | `tasks`: `[{"id", "capability", "depends_on": [ids]}]` (tasks without a span become `skipped`) |
| a decision | starts with `decision.` | anything; your rules read it |
| the state when the work was planned | `state.snapshot` | `snapshot`: a dict |
| a replan | `replan` | `failed_steps`, `replacement_steps` (task ids) |
| work done only for its effect | any | `side_effect: true` |

A span's error is the `error` of its `span.end` event (pai-trace: `span.set_error(...)`).

### Worked example: a build pipeline

```python
import asyncio
from pai_trace import Tracer, TraceStore, get_tracer, set_tracer
from pai_causal import build_graph, diagnose

store = TraceStore(persist_dir=None)
set_tracer(Tracer(store))

PLAN = [
    {"id": "fetch", "capability": "git.clone", "depends_on": []},
    {"id": "build", "capability": "make.build", "depends_on": ["fetch"]},
    {"id": "deploy", "capability": "k8s.apply", "depends_on": ["build"]},
]


async def pipeline() -> None:
    t = get_tracer()
    with t.start_trace("pipeline.run", trace_id="run-42"):
        async with t.span("state.snapshot", snapshot={"runners": 2}):
            pass
        async with t.span("plan", tasks=PLAN):
            async with t.span("task:git.clone", task_id="fetch", capability="git.clone", device_id="runner-1"):
                pass
            async with t.span("task:make.build", task_id="build", capability="make.build", device_id="runner-1",
                              inputs=[{"from_task": "fetch"}]) as sp:
                sp.set_error("connection to the cache timed out")
            # deploy never runs


asyncio.run(pipeline())
g = build_graph(store.get_trace("run-42"))
d = diagnose(g)
d.failure_id            # "task:build"
d.root_cause.code       # "device_timeout" (from the error text)
d.confidence            # "high"
diagnose(g, "task:deploy").summary   # "task:deploy was skipped, so the cause is what it waited for. ..."
```

### Your own names

```python
from pai_causal import TraceSchema, build_graph

schema = TraceSchema(
    task_prefixes=("step/",),        # span names of tasks
    task_id_attribute="step",
    plan_span="workflow",
    decision_prefixes=("scheduler.pick",),
    state_span="env.snapshot",
    replan_span=None,                # None turns a feature off
    edge_hooks=(my_hook,),           # (graph, BuildContext) -> None: add your own edges (spans, node ids, attempts)
)
g = build_graph(events, schema)      # events: TraceEvent objects or their dicts (load_events(path) reads a file)
```

## Diagnosis

`diagnose(graph, failure_id=None, *, annotate=False, rules=DEFAULT_RULES)`:

1. Picks the failure (none given: the failed tasks no other failure leads to; a skipped task is explained by what it
   waited for).
2. Runs the rules: `RuleSet.failure` on the failure and its failed ancestors over `DEPENDS_ON` / `CONSUMED`,
   `RuleSet.upstream` on ancestors that succeeded, `RuleSet.temporal` on earlier failures with no verified link.
3. Ranks: verified before circumstantial, furthest upstream first, then time. A candidate with no verified path to the
   failure is only temporal and never the root cause.
4. Confidence: `high` (one verified cause or a chain), `medium` (competing verified causes, or a circumstantial one),
   `low` (only temporal), `unknown` (nothing explains it; the raw error is the evidence).

`DEFAULT_RULES` maps the failing step's own error text to a code (`permission_needed`, `file_access_denied`,
`device_offline`, `device_timeout`, `no_space`, `declined`, `incompatible_version`). Add your own:

```python
from pai_causal import DEFAULT_RULES, RuleSet, diagnose, error_text_rule, make_cause
from pai_causal.analyzer import snapshot_of


def rule_no_runner(graph, node):
    """Verified: the scheduler recorded that it found no runner."""
    out = []
    for d in graph.children(node.id):
        if d.name == "decision.runner" and d.attributes.get("chosen") is None:
            out.append(make_cause("no_runner", d.id, "no_runner", "verified", ["no runner was free"],
                                  {"no_runner": ("No runner was free.", "Add a runner.")}))
    return out


rules = RuleSet(failure=(*DEFAULT_RULES.failure, rule_no_runner), temporal=DEFAULT_RULES.temporal)
diagnose(g, rules=rules)
```

Helpers for rules: `analyzer.data_ancestors`, `verified_path`, `snapshot_of`, `subtree`, `capability_of`, `device_of`,
`attempts_of`.

## Across runs

- `compare(good, bad, differs=...)`: what changed between two runs (each differ `(good, bad) -> list[Change]`; the
  default compares the snapshot's top-level keys) plus each task's outcome.
- `analyze_traces(graphs, min_repeat=3, rules=..., version_of=...)`: causes that repeat, per device and capability, and
  failure rates per capability, device and (with `version_of(graph, task) -> "name@version"`) component version.
- `Proposal` and `Ledger`: an application maps a diagnosis to proposals (text for a person; `auto_executable` is always
  False); the ledger remembers which were shown and whether the cause recurred on later runs (in memory, bounded).
- `graph_view(graph)` / `diagnosis_view(diagnosis)`: bounded JSON for an API or a page (400 nodes, cut strings).

## Tests

`pytest packages/pai-causal/tests`: a pipeline trace recorded with pai-trace under the default schema, a custom schema
with an edge hook, pluggable rules, compare / patterns / ledger / view, and a guard that no module imports the PAI backend
and nothing but the standard library and `pai_trace`.

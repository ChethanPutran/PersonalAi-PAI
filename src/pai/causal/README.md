# pai.causal — causal execution graph (Step 1)

Turns one stored request trace (`data/traces/<day>/<trace_id>.jsonl`) into a graph that can be searched for causes.
Offline and read-only: nothing here runs on the request path, and it imports only the standard library.

```python
from pai.causal import build_graph_from_file, EdgeType
g = build_graph_from_file("data/traces/2026-12-08/<request_id>.jsonl")
for failure in g.failures():
    print(failure.id, failure.error, [n.id for n in g.ancestors(failure.id)])   # possible causes, nearest first
```

- **Edges point cause -> effect**, so the ancestors of a failure are its candidate causes.
- Nodes: `goal` (trace root), `task` (`dag.task:*` spans, retries are `task:<id>#2`), `decision` (`router.resolve`,
  `orchestrator.route`), `operation` (other spans, LLM calls), `observation` (tool results, error events).
  Planned tasks that never ran are `skipped` with the reason.
- Edges: `TRIGGERED` (call stack), `DEPENDS_ON` (`TaskSpec.depends_on`, dependency -> dependent), `PRODUCED` (span -> its
  observation). Every edge has an `evidence` level (`temporal | verified_dependency | hypothesis | verified_causal`);
  Step 1 only creates `verified_dependency` edges. Time order alone is never recorded as a cause.
- Not yet (needs new events from the runtime, Step 2): routing alternatives, data lineage (`CONSUMED`), device/state
  snapshots (`EXECUTED_ON`, `state` nodes). Root-cause ranking is Step 3.

Tests: `.venv/bin/python -m pytest tests/causal -q`.

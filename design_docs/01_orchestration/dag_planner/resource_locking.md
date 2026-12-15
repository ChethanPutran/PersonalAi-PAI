# Resource Locking Between Parallel Steps

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-026 |
| Title | Keeping parallel steps from racing on the same file (resource keys and implicit ordering) |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | **Implemented, on by default since 2026-12-15** (`orchestration.resource_locks`, default `true`, ISS-0330): manifest field, ordering module, scheduler wiring, tests. File plugins declare `resources` since `files_server` 1.1.6 and `files` 1.2.2 (Android `files` 1.1.x still relies on the code table). Prompt `goal_decomposition` v1.3.9 asks the planner to order such steps itself. Live tiers 0 and B compared before/after the default change (section 8) |
| Created / Updated | 2026-12-13 / 2026-12-15 |
| Version | 1.3 |
| Related | [task_graph_design.md](task_graph_design.md) (concurrency caps, `$ref` implied edges), [task_references_design.md](task_references_design.md), [plan_checks.md](plan_checks.md), [foreach_fan_out.md](foreach_fan_out.md), [../resource_aware_routing.md](../resource_aware_routing.md) (a different "resource": device load) |
| Implementation references | `planning/dag_scheduler.py` (`execute` launch loop, `_with_implied_dependencies`, `_detect_cycle`), `planning/artifacts.py` (`FILE_PARAMETERS`, `PATH_LIKE_PARAMETERS`, `load_manifest`, `x-pai-kind: file`), `plugins/manifest_models.py` (`CapabilitySpec`, `sideEffects`), `prompts/planning/goal_decomposition/v1.3.8.j2` |

## 2. Problem Statement

The scheduler starts every step whose `depends_on` are all complete, at once. The planner prompt tells the model that steps that do not depend on each other run in parallel. Nothing checks that two such steps touch the same thing. A plan such as "write the report to /data/pai/r.txt" and "read /data/pai/r.txt" with no edge between them, or two writes to one file, or a `files.move` of a file that a sibling step is reading, runs in whatever order the network and the devices happen to finish. The result is a different answer on different runs, a read of a half-written file, or a lost write. The only protection today is the model putting a `depends_on` edge where it should, and the plan checks (`plan_checks.md`) do not look for it (a search of `planning/` for path conflicts finds none).

Two things that look similar are NOT this problem: how many steps one device or one user runs at once (`max_in_flight_per_device`, `max_parallel_steps_per_user`, resource-aware routing) limit load, not correctness; and `$ref` already adds an implied edge when a step reads another step's output (`_with_implied_dependencies`).

## 3. Goals and Non-Goals

Goals
1. Two steps of one plan that would conflict on the same resource run in plan order, deterministically, without relying on the model to say so.
2. The ordering is visible: the added edge is in the plan view, the trace and the cancel/timeline views like any `depends_on`.
3. No conflict, no change: steps that touch different things, or only read the same thing, still run in parallel.
4. Behind a flag, default off, then on after a live-planner comparison (on since 2026-12-15).

Non-goals: locking across different requests or users (section 10); locking resources a step names only at run time through a `$ref` value (the `$ref` edge already orders it behind its producer; a conflict between two such steps is not detectable at plan time); deadlock detection beyond the cycle check; making a capability that is not atomic atomic; Windows path semantics (case folding, drive letters) in the first version.

## 4. Current Implementation (verified)

- `DAGScheduler.execute` launches every ready step (`all(d in completed or d in external for d in t.depends_on)`), bounded only by the per-run semaphore and the per-user cap.
- `_with_implied_dependencies(spec)` appends the producer of every `$ref` to `depends_on` when `orchestrator.task_references` is on. This is the precedent: an edge the scheduler adds because it can see a dependency the plan did not state.
- `_detect_cycle` rejects a cyclic plan before running.
- The planner already knows which parameters name files: `FILE_PARAMETERS` (the READ side: `files.read|grep|hash|stat` `path`, `files.copy|move` `source`, ...) and manifests may mark a parameter `x-pai-kind: file` (`load_manifest`). `PATH_LIKE_PARAMETERS` lists names that hold a path. There is no record of whether a capability reads or writes what it names: `files.write`, `files.delete`, `files.mkdir`, `files.move` (destination) and `files.extract` are absent from `FILE_PARAMETERS`, and `sideEffects` is `None` in every shipped `files_server` manifest.
- File capabilities (`files_server`, `files`): `files.read|stat|hash|grep|diff|du|list|read_many` read; `files.write` (with `append`), `files.delete` (with `recursive`), `files.mkdir`, `files.copy` (`source` read, `destination` write), `files.move` (`source` removed, `destination` written), `files.archive` (`source` read, `destination` written), `files.extract` (`source` read, `destination` written).

## 5. Proposed Design

### 5.1 Declare what a capability touches

A capability declares the resources its parameters name and how it uses them, in the manifest, next to the existing parameter schema:

```json
"resources": [
  {"param": "source",      "kind": "path", "mode": "read"},
  {"param": "destination", "kind": "path", "mode": "write"}
]
```

- `kind` is `path` in the first version (a device-local file or directory). The field is a list of objects so other kinds (a document id, a note id, a schedule) can be added without a new mechanism.
- `mode` is `read` or `write`. `write` covers anything that creates, changes or removes the resource (`delete`, `move` source, `mkdir`).
- A flag `recursive: true` on an entry (or a parameter name read from the call, e.g. `files.delete` with `recursive`) says the key covers everything under the path. First version: the entry may name `"recursiveParam": "recursive"`.
- Manifest and `manifest.schema.json` change together (`tests/plugins/test_manifest_schema.py` fails on drift), validated like `minMemoryMb`/`undoHint`: bounded list (at most 8), parameter must exist in the capability's schema.
- A capability with no `resources` is unconstrained (today's behaviour). Built-ins that touch server state (notes, documents, `artifact.create`) are out of scope for the first version.
- Because a released plugin version is immutable, the shipped file plugins get a new patch version with the field. Until a device has it, a code fallback table for the file families (same place and pattern as `FILE_PARAMETERS`) supplies the declaration, so the feature works on today's plugins; the manifest value wins when present.

### 5.2 Derive a key per step

At the start of `execute`, for each step with declared resources, build its list of `(device, kind, normalized value, mode, covers_subtree)`:
- `device` is the step's `preferred_device` if set, else the planner-chosen device if known, else `"*"` (unknown device; treated as conflicting with every device, the safe side). Two steps on different known devices never conflict.
- The value must be a literal string after `$ref` resolution rules: a parameter that is a `$ref` makes the entry UNKNOWN and it produces no key (section 3 non-goal); a literal is normalized with `posixpath.normpath` after expanding nothing (no `~`, no env, no symlink resolution: the server cannot see the device's filesystem, and the device re-checks every path against its own folder rules).
- A relative path or one that normalizes to `..` is used as is (it will fail on the device); it just yields a key that conflicts only with the identical string.

### 5.3 Add ordering edges, in plan order

Steps are taken in the order the planner listed them. For every pair `i < j` where no dependency path already orders them, and where their keys conflict, add `i` to `j.depends_on` (an "implicit" edge, recorded in `spec.metadata["resource_edges"] = [{"after": "task_i", "on": "path", "mode": "write/read"}]` so the plan view and trace can say why).

Conflict rule (per matching key):

| earlier \ later | read | write |
|---|---|---|
| read | no conflict | conflict |
| write | conflict | conflict |

Keys match when the devices overlap and the paths are equal, or one is a prefix directory of the other and the shorter one covers its subtree (`files.delete` recursive of `/data/pai/x` conflicts with `files.read` of `/data/pai/x/a.txt`; a plain `files.write` of the directory path does not).

Edges only ever point from an earlier list position to a later one, so edges alone cannot create a cycle; a step the plan ALREADY made depend on a later one (a forward `depends_on`) could, so `_detect_cycle` runs after adding edges and an edge that would close a cycle is dropped and recorded as `resource_edge_skipped` in the trace (the plan's own ordering wins; the planner stated it on purpose).

The result is deterministic: the same plan always gets the same edges. "Plan order wins" is an assumption stated to the planner: the prompt (v1.3.9) asks it to list the step that must happen first earlier AND to add the `depends_on` itself; the scheduler's edge is the safety net, and list order only breaks the tie when the planner left a pair unordered.

### 5.4 Where it lives

- `planning/resources.py` (new, stdlib only): `declared(spec, manifests)`, `keys_of(spec)`, `conflict(a, b)`, `add_resource_edges(specs, manifests) -> (specs, edges)`. Pure functions, unit tested without a scheduler.
- `DAGScheduler.execute` calls it once, right where `_with_implied_dependencies` is applied, behind `orchestrator.resource_locks` (default `true` since 2026-12-15). It also runs for a staged plan's next stage, a replan's `r<N>_` steps and a resumed plan (all go through `execute`); stage 1 has finished before stage 2 starts, so cross-stage conflicts cannot occur.
- `PlanVerifier` does NOT reject a plan for a conflict: it is fixed silently by ordering, and surfaced as a trace attribute (`resource_edges`) and in the plan view. (An optional later check can tell the planner so it learns the habit; not needed for correctness.)
- Interaction with the per-user cap (`max_parallel_steps_per_user`) and the per-device in-flight slots: edges only reduce parallelism, so both stay within their limits. Interaction with `$ref`: the two kinds of edge are independent; both are `depends_on`.
- Confirmation: an ordered step still asks for its own confirmation when its turn comes, so the dialog shows the real, resolved parameters as today.

## 6. Design Alternatives

| Option | Why not (first version) |
|---|---|
| Runtime lock table (async read/write locks acquired just before `TaskManager.run`) | Needed for paths only known at run time, but it hides ordering from the plan view and the confirmation timing (a step could hold a user's approval dialog open while waiting on a lock), and needs deadlock handling. Kept as the later extension for `$ref`-derived paths |
| Ask the planner to add edges (prompt only) | Today's behaviour; stochastic, and cannot be proven by a unit test |
| Device-side file locks | The device sees one call at a time and cannot know what the plan intended; it also does not cover non-file resources |
| Serialize every step that has a side effect | Throws away the parallelism the DAG exists for; reads of the same file are harmless |
| Infer conflicts from `sideEffects` alone | `sideEffects` says how reversible a call is, not what it touches |

## 7. Implementation Plan

| Step | Task | Status |
|---|---|---|
| 1 | `resources` field on `CapabilitySpec` and `manifest.schema.json`, validation (parameter exists, at most 8), docs in `manifest_and_schema.md` | Done 2026-12-13 |
| 2 | `planning/resources.py` with the fallback table for the file families, pure functions and unit tests (the conflict table, subtree cover, unknown device, `$ref` value gives no key, no-conflict plans unchanged, deterministic edges, cycle guard) | Done 2026-12-13 |
| 3 | Wire into `DAGScheduler.execute` behind `orchestrator.resource_locks`; trace attributes `resource_edges`, `resource_edge_skipped`; plan view shows the edge | Done 2026-12-13 |
| 4 | Scheduler tests: a write and a read of one file run in order though the plan has no edge, two reads still overlap (timing with events, not sleeps), different devices overlap | Done 2026-12-13 |
| 5a | New patch version of the file plugins declaring `resources` (`files_server` 1.1.6, `files` 1.2.2); a test keeps the manifests and the code table identical | Done 2026-12-13 |
| 5b | Prompt note: rule 4 of `goal_decomposition` v1.3.9 says tasks that write a shared file are not independent (list the first one earlier, add `depends_on`); readers stay independent | Done 2026-12-13 |
| 5c | Live-planner comparison before default-on | Done 2026-12-15 (tiers 0 and B, section 8) |
| 6 | Update `task_graph_design.md`, `ISSUES.md`, `PROJECT_STATUS.md`, `COVERAGE.md` | Done 2026-12-13 (for steps 1 to 4) |

## 8. Implementation Status

Built 2026-12-13 (ISS-0267), with `orchestration.resource_locks` **off** by default; **on by default since 2026-12-15** (ISS-0330).

**Default change (2026-12-15).** Cause: the planner prompt's rule 4 (sort id RULE-04b: "tasks on the same file where one writes, moves or deletes: order them") was the only thing keeping such steps apart in a default install, so a delete or overwrite could race a read of the same file whenever the model forgot the `depends_on`. Review before flipping:
- Completeness: every `files.*` capability of `files`, `files_server` and `files_android` has a declaration (manifest `resources`, or `FILE_FALLBACK`; a test keeps them identical). Built-ins that touch server state (notes, documents, artifacts) and paths that arrive through a `$ref` are not covered (section 10); that leaves ordering incomplete, never wrong.
- No deadlock: an edge is added only from an earlier list position to a later one and only when no dependency path exists in either direction, so the graph stays acyclic (`_detect_cycle` still runs after it). No lock is held while waiting: a step simply is not launched until its predecessor finished, so the per-run semaphore, the per-user step cap and the per-device in-flight slots are never held by a waiting step. A step waiting on another step's confirmation dialog waits like any `depends_on`.
- Failure semantics: an added edge is a normal `depends_on`, so when the earlier step fails, is declined or is cancelled, the later step is SKIPPED ("dependency failed"). That is the fail-safe choice (no delete of a source whose copy failed, no read of a half-written file) and is what the prompt already asked the model to write; a skipped step is not a failure for replanning (`recovery.failed_steps` ignores `skipped`).
- Stages, replan, resume, hierarchical: all go through `DAGScheduler.execute`, which adds the edges for that run's steps; steps of an earlier stage are finished before the next stage starts (and are only `$ref` labels, never in the list), a replan's kept steps are `prior_outputs` (already completed, so an edge to them is satisfied at once), and hierarchical outline steps run one plan at a time. foreach (PAI-ORCH-006, not built): its children take `$item` values, which give no key, so only their `$ref` edge orders them; phase A is read-only, so children cannot conflict with each other.
- Latency: computing the edges is a pairwise comparison of a few literal paths (microseconds for a plan of 10 steps). Wall-clock cost appears only when two steps really conflict: they now run one after the other instead of racing; plans that only read, or touch different paths/devices, are unchanged.
- Evidence: `tests/planning/test_resource_ordering.py` (conflict table, subtree, determinism, no cycle, ordering with the flag, two reads still overlap), `tests/planning/test_planning_safety_checks.py` (the default; a read ordered behind a failed write is skipped while an unrelated read runs); the backend suite with the default on; live tiers 0 and B (5 runs, concurrency 4) before/after the change in the same PR (ISS-0330 records the numbers). The live tiers check plans, not execution; ordering is applied after planning, so it cannot change what the planner produces.


- `plugins/manifest_models.py` `ResourceUse` + `CapabilitySpec.resources` (at most 8; every named parameter and `recursiveParam` must exist in the capability's schema) and `manifest.schema.json` `resourceUse`, changed together.
- `planning/resources.py`: `FILE_FALLBACK` (the `files.*` capabilities of `files`, `files_server` and `files_android`), `load_manifest` (called by `PluginManager.initialize` next to the file-parameter registry; a manifest declaration wins), `keys_of`, `conflicts`, `add_resource_edges(specs) -> (specs, added, skipped)`.
- `DAGScheduler.execute` calls it right after the `$ref` implied edges when `resource_locks` is on and records `resource_edges` / `resource_edges_skipped` on the `dag.execute` span; each ordered step carries `metadata["resource_edges"] = [{after, path, mode}]`. `TaskOrchestrator` copies the flag from `orchestration.resource_locks`.
- Differences from the proposal: a read capability may declare a directory as `recursive` (`files.grep`, `files.du`, `files.archive` source, `files.extract` destination are subtree uses in the fallback table), and `files.list` / `files.delete` take it from their own `recursive` argument. A step the plan already ordered the other way round is not changed and is reported in `skipped`; no cycle check is needed because an edge is added only when no path exists in either direction.
- Tests: `tests/planning/test_resource_ordering.py` (conflict table, subtree, normalization, `$ref` gives no key, determinism, scheduler ordering with the flag on and unchanged behaviour with it off, two reads still overlap, manifest validation and loading).

## 9. Testing and Validation

Pure-function tests cover the whole conflict table. Scheduler tests use the existing fake task manager with events to prove ordering and overlap without timing guesses (the pattern in `tests/planning/test_per_user_step_cap.py`). A manifest test checks the schema and the Pydantic model agree. `tests/planning/live/` is run once before the flag is turned on, to check the planner keeps producing plans the verifier accepts.

## 10. Known Limitations and Future Work

- Two different requests (or a schedule and a chat request) of one user can still race on one file; closing it needs a per-user, per-device lock table that outlives a run. Not designed here.
- Paths are compared as strings: a symlink, a bind mount, a relative path or `~` can alias a path the server treats as different. The device's folder rules stay the real boundary.
- A step whose path comes from a `$ref` (for example the entries of a listing) has no key; only its `$ref` edge orders it.
- A plan whose listed order is not the intended order gets the wrong direction for a conflicting pair; the prompt states the rule, but it is the planner's responsibility.
- Case-insensitive file systems (Windows, macOS default) are not folded.
- Non-file resources (notes, documents, schedules) are not declared yet.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-15 | 1.3 | `orchestration.resource_locks` on by default after the review in section 8 | ISS-0330 |
| 2026-12-13 | 1.2 | Prompt v1.3.9 rule 4 | ISS-0267 |
| 2026-12-13 | 1.1 | `files_server` 1.1.6 and `files` 1.2.2 declare `resources` | ISS-0267 |
| 2026-12-13 | 1.0 | Built behind `orchestration.resource_locks` (off) | ISS-0267 |
| 2026-12-13 | 0.1 | Initial proposal | Delivery item 8 |

## 12. References

[task_graph_design.md](task_graph_design.md), [task_references_design.md](task_references_design.md), [plan_checks.md](plan_checks.md), `design_docs/ISSUES.md`.

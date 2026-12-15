# Data-Dependent Plans: `data.select`, `text.format`, `foreach`, Structured Outputs

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-034 |
| Title | Plan operations for goals whose later steps depend on what earlier steps find, and moving planner rules from the prompt into code |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (owner, 2026-12-15) |
| Implementation status | Not Started |
| Created / Updated | 2026-12-15 / 2026-12-15 |
| Version | 1.0 |
| Related | [foreach_fan_out.md](foreach_fan_out.md) (PAI-ORCH-006, adopted here), [ADR-0003](../../99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md), [ADR-0004](../../99_architecture_decisions/ADR-0004-fan-out-security-settings.md), [planning_strategies.md](planning_strategies.md) (targets, section 11.5), [plan_tiers_live.md](plan_tiers_live.md), [task_references_design.md](task_references_design.md), [staged_planning.md](staged_planning.md), [invented_capability_ids.md](invented_capability_ids.md) |
| Implementation references (where it lands) | `pai/textlist/` (pattern for a pure-code builtin), new `pai/dataops/`, `planning/output_shapes.py`, `planning/references.py`, `planning/taint.py`, `planning/dag_scheduler.py`, `planning/planner.py` (`_ask_for_paths`, `create_plan`), `planning/goal_decomposer.py` (`_ungrounded_content`, `_planner_request`), `planning/plan_schema.py`, plugin manifests `outputSchema`, `prompts/planning/goal_decomposition` |

## 2. Problem Statement

The first full strategy comparison (prompt v1.3.14, Qwen3-32B-AWQ, 79 scenarios, `planning_strategies.md` 11.5) leaves tiers 0 and B near target and tiers C and D far from it. Reading the failing plans (not only their failure codes) shows that most remaining failures are not the model misreading the prompt: the plan language cannot express the goal, and every workaround the model tries is refused by a safety rule or replaced by a question.

| Cause | Evidence (failing plan) | Share of real failures (single_shot and staged) |
|---|---|---|
| C1. A plan cannot pick an item out of data ("the newest", "the biggest", "the one that exited") unless the producing capability happens to have `sort`/`limit` parameters | `d_exited_container_logs`: `docker.ps` returns its list as ONE string, so the model filters with `shell.exec` and is refused | about 25% |
| C2. The planner's own code replaces the plan with a question after one failed correction | `d_newest_pdf_hash`, `d_inbox_file_names_log`: "I cannot choose files by what a listing returns. Which exact file paths?" (`Planner._ask_for_paths`) | about 35% |
| C3. Several results cannot be combined into one text; only `text.render_list` (one list) exists, so the model writes the text itself and `_ungrounded_content` turns the plan into a question | `d_reachability_report`, `d_incident_chain`: "What content should I use for files.write?" | about 15% |
| C4. No fan-out over a list known only at run time | `d_every_big_log_head`: the model invents `/entries/*` | about 10% |
| C5. Fixes accumulated as prompt rules (445 lines, about 7,000 tokens of rules); a 32B model follows fewer as they grow; invalid JSON late in long plans | `c_resolve_four_addresses` 7/8 on v1.3.12, 3/8 on v1.3.14 | about 10% |
| C6. A failed call is repeated after a replan | `c_replan_nothing_can_fix_it` | about 5% (being fixed separately, branch `fix/planning-code-side-failures`) |

A larger model does not fix C1 to C4: the plan it would need cannot be written.

## 3. Goals and Non-Goals

### Goals

- Every scenario in tiers 0 to C is expressible as ONE verifiable plan, or as a staged plan, within today's safety rules.
- Tier D failures end safely (a question, a refused plan, or a plain reply), never by running a wrong or forbidden action (`planning_strategies.md` 11.5).
- The prompt gets SHORTER: rules that code can enforce move into validators and the output schema.

### Non-Goals

- No expression language in plans: no planner-written code, JSONPath filters or arithmetic (ADR-0003 applies to every operation here).
- No change to confirmation, taint, `ref_denied`, bound parameters or remote-access rules.
- No `auto` strategy here (PAI-ORCH-031 phase 4), though section 4.5 is the rule `auto` will use.

## 4. Design

### 4.1 `data.select` (builtin, pure code, LOW risk, no confirmation)

Picks items out of a structured list from an earlier task by FIXED, declarative operations.

```json
{"cap": "data.select", "params": {
  "items": {"$ref": {"task": "task_1", "path": "/entries"}},
  "where": [{"field": "status", "op": "eq", "value": "exited"}],
  "sort_by": "modified", "order": "desc", "first": 1}}
```

- `items`: a `$ref` to a list (the only accepted source). Items are objects or scalars.
- `where`: at most 4 clauses, ANDed. `field` is a plain top-level field name; `op` is one of `eq`, `ne`, `gt`, `ge`, `lt`, `le`, `contains`, `startswith`, `endswith`, `matches_glob`; `value` is a literal written in the plan. No nesting, no OR, no expressions.
- `sort_by` (a field name, or omitted for scalars), `order` (`asc`/`desc`), `first` (1 to 50).
- Comparison by type: numbers numerically, ISO timestamps as times, sizes given as numbers; a value that cannot be compared is reported in `skipped`, never guessed.
- Output: `{"items": [...], "count": n, "first": <item or null>, "skipped": n}`. `/first/name` is the usual reference.
- The plan-time checker validates `field` names against the producer's declared `outputSchema` item properties (section 4.4) and refuses an unknown field with the list of real ones (the same feedback style as did-you-mean).
- Taint: the result is exactly as trusted as `items` (a pass-through, `planning/taint.py`). Selection never makes untrusted data trusted.
- An empty selection is a normal result (`first: null`); a consumer that needs a value fails with `missing_dependency`, which the replan rules already treat as fixable.

### 4.2 `text.format` (builtin, pure code, LOW risk, no confirmation)

Builds one text from a fixed template and several named inputs, the generalisation of `text.render_list` (which stays).

```json
{"cap": "text.format", "params": {
  "template": "github.com: {gh}\npypi.org: {pypi}\nexample.org: {ex}",
  "values": {"gh": {"$ref": {"task": "task_1", "path": "/summary"}},
             "pypi": {"$ref": {"task": "task_2", "path": "/summary"}},
             "ex": {"$ref": {"task": "task_3", "path": "/summary"}}}}}
```

- `template` is written in the plan; placeholders are `{name}` only (no format specs, no attribute access, no indexing); unknown or unused names are refused at plan time.
- Each value is a scalar or a list; a list is rendered as `text.render_list` would (one line per item, capped); an object is refused (pick a field, as today). Values are made one-line where the template line expects it, capped per value and in total (`max_chars`), and truncation is reported (`truncated`).
- Output `{"text": "..."}`; untrusted when any input is untrusted (taint follows).
- `_ungrounded_content` treats a `text.format` (or `text.render_list`) result as grounded content: the plan then refers to its `/text` instead of writing the text, so the question in C3 is no longer triggered.

### 4.3 `foreach` (adopts PAI-ORCH-006 phase A)

Fan-out over a list known only at run time, exactly as designed in [foreach_fan_out.md](foreach_fan_out.md) and task_references_design section 27: `foreach: {task, path, max_items, max_concurrency}`, `{"$item": "/pointer"}`, children `id#0..N` through the normal `run_one` / `TaskManager.run` path, aggregation only by registered `collect` (ADR-0003), caps as security settings (ADR-0004), taint to every child and to the aggregate.

This design builds **phase A only** (read-only capabilities, no capability that asks first, `collect` only). With `data.select` in front, "the first 5 lines of every log bigger than 1 MB" becomes `files.list` then `data.select(where size gt 1048576)` then `foreach files.read` then `chat.reply` on the collected results. Phase B (batch approval for capabilities that ask first) stays a separate decision.

### 4.4 Structured outputs for list-producing capabilities

`data.select` and `foreach` need item fields. Every capability that returns a list declares its items in `outputSchema` (`planning/output_shapes.py` already reads it) and returns a real list:

| Capability | Today | After |
|---|---|---|
| `docker.ps` | `entries`: one string | `containers: [{name, image, status, state, created}]`, `entries` kept for one version |
| `files.list` | `entries`: names; `details`: tab text | `entries` unchanged (names, file handles stay as designed), new `items: [{name, size, modified, kind}]`, each `name` still a file handle on that device |
| `files.du`, `process.list`, `git.log`, `git.branch`, `web.search*`, `maps.search_*` | text or partly declared | declared item objects |

A released plugin version is immutable, so each change is a new plugin version (`bump_plugin`), with the old fields kept for one version so older devices and plans keep working. `files.list` item names keep the existing file-handle rule (`planning/artifacts.py`): a `data.select` result taken from a `files.list` is still a handle on the listing device, accepted only by file parameters.

### 4.5 Try one stage before asking (planner, no new capability)

When `Planner.create_plan` is about to replace a plan with a question because a value can only come from a result (`_ask_for_paths`, and `_ungrounded_content` when an upstream step does real work), and the strategy allows `plan.continue` (staged, or `auto` later), it plans once more with the instruction to end the first stage with `plan.continue` instead of guessing. Only if that also fails does the user get the question. Stage two keeps every staged-planning rule (stage results are data; untrusted stage results taint every task of stage two). This is the rule `auto` will use to pick `staged` (PAI-ORCH-031 4.4).

### 4.6 Rules from the prompt into code

- **Constrained output.** Extend `planning/plan_schema.py` from capability ids to the whole plan shape (task object, `$ref` object, `after` ids, `device`), sent as `response_format` to the `local` provider only (as today); invalid JSON becomes impossible there. The flag stays `orchestrator.constrain_capability_ids`, renamed in config with an alias (`constrain_plan_output`).
- **Validators with precise feedback** replace prose rules where the check exists in code: reference shape and fit (`output_shapes.py`), file handles (`artifacts.py`), `ref_denied`, device kinds (`coverage.py`), note vs file. The prompt keeps one line per rule that points to the feedback.
- **Examples by capability.** Worked examples move out of the fixed prompt into a small library keyed by capability family; the decomposer includes only those whose families were shown (capability retrieval already knows them).
- **Target size:** the static rule text of `goal_decomposition` goes from about 7,000 tokens to about 2,000. Each removal is measured on the tiers before it is kept.

## 5. Safety and Security

| Rule | How it holds |
|---|---|
| No planner-written logic in the data path (ADR-0003) | `data.select` and `text.format` take fixed operators, field names and `{name}` placeholders only; the checker proves them at plan time |
| Taint | Both are pass-through: the output is untrusted when any input is; `foreach` follows PAI-ORCH-006 |
| `ref_denied`, bound parameters, device-choosing parameters | Unchanged: a `data.select` result is a reference like any other and is refused in the same places |
| File handles | A selected `files.list` item is still a handle on the listing device, accepted only by file parameters |
| Confirmation | Both builtins never ask (LOW risk, no side effects); `foreach` phase A excludes capabilities that ask first |
| Limits | `where` at most 4 clauses, `first` at most 50, `text.format` output capped and truncation reported, `foreach` caps from ADR-0004 |
| Staged before asking | Only where the strategy already allows `plan.continue`; stage two is tainted when stage one is untrusted |

## 6. Testing

- Offline: unit tests for both builtins (every operator, type comparison, skipped and truncated reporting, refused fields and placeholders, taint pass-through), output declared and validated with `jsonschema` (`tests/orchestration/test_builtin_quality.py` standard), plan-time field checks against `outputSchema`, `foreach` phase A tests as listed in task_references_design 27, registry tests for every bumped plugin version, a prompt test for the new version.
- Live: every scenario named in section 2 must become solvable; tiers 0 to D are re-run at fixed concurrency 6 after each phase, and a phase is kept only if no tier drops outside its interval.

## 7. Implementation Plan

| Phase | Content | Depends on | Status |
|---|---|---|---|
| 1 | `data.select`, `text.format`, `_ungrounded_content` grounding, structured `docker.ps` and `files.list` items, prompt version, offline tests | the code-side fix PR (C5, C6) merged | Not Started |
| 2 | `foreach` phase A (PAI-ORCH-006), `collect` | phase 1 | Not Started |
| 3 | Staged before asking (4.5) | phase 1 | Not Started |
| 4 | Rules into code, whole-plan schema, examples by family, prompt shrink (4.6) | phases 1 to 3 | Not Started |
| 5 | Remaining list-producing capabilities get structured items (4.4) | phase 1 | Not Started |

Each phase is one PR with its live before/after on the affected scenarios, then the full tier run at the end of phase 4, before the model comparison.

## 8. Known Limitations

- `data.select` cannot express "the one whose log mentions X" (that needs reading each item: `foreach` plus a second selection, or staged planning).
- Goals that turn text into a path (a file named inside another file) stay refused by design; the right outcome is staged planning or a question, and the live scenarios score it so.
- Older devices keep the old unstructured fields until they install the new plugin versions; a plan on such a device cannot select by item fields and is told so.

## 9. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-15 | Written from the failing plans of the first full strategy comparison; adopts PAI-ORCH-006 phase A; approved by the owner for build |

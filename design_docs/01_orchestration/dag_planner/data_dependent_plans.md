# Data-Dependent Plans: `data.select`, `text.format`, `foreach`, Structured Outputs

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-034 |
| Title | Plan operations for goals whose later steps depend on what earlier steps find, and moving planner rules from the prompt into code |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (owner, 2026-12-15) |
| Implementation status | Phases 1 and 3 built (2026-12-15); phase 5 built (2026-12-15, 7.3 and 7.6: contract files, `unsupported`, native and Android rebuilds, description floor, overlap decisions; the last native gap closed by computer_control 1.0.6 Linux, ISS-0339); phase 4 built (2026-12-15, 7.4: prompt v1.3.16, duplicates and code-enforced rules cut, family rules rendered per shown family; 7.7: prompt v1.3.18 core rewrite, whole-plan constrained schema behind `orchestrator.constrain_plan_output`, off, measured no gain, removed 2026-12-31); phase 2 built (2026-12-15, 7.5: `foreach` phase A, `collect`, prompt v1.3.17) |
| Created / Updated | 2026-12-15 / 2026-12-30 |
| Version | 2.3 |
| Related | [foreach_fan_out.md](foreach_fan_out.md) (PAI-ORCH-006, adopted here), [ADR-0003](../../99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md), [ADR-0004](../../99_architecture_decisions/ADR-0004-fan-out-security-settings.md), [planning_strategies.md](planning_strategies.md) (targets, section 11.5), [plan_tiers_live.md](plan_tiers_live.md), [task_references_design.md](task_references_design.md), [staged_planning.md](staged_planning.md), [invented_capability_ids.md](invented_capability_ids.md) |
| Implementation references (where it lands) | `pai/dataops/` (`text.render_list` moved in from `pai/textlist/` by PAI-BIP-009), `planning/output_shapes.py`, `planning/references.py`, `planning/taint.py`, `planning/dag_scheduler.py`, `planning/planner.py` (`_ask_for_paths`, `create_plan`), `planning/goal_decomposer.py` (`_ungrounded_content`, `_planner_request`), `planning/plan_schema.py`, plugin manifests `outputSchema`, `prompts/planning/goal_decomposition` |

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
- Plugin contracts change capability shapes only, never their risk level, permissions or confirmation.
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

The first stage of such an attempt (the probe) may hold only steps that read and never ask first: an allow-list of read-only capabilities (`planning/stage_first.py` `PROBE_CAPABILITY_IDS`), each below HIGH in the static risk registry and declaring no confirmation. A probe plan with any other step, or with no finding step, is not run: the user gets the question. Questions that no read-only step can answer stay questions: a destructive target the user did not name (`_ungrounded_destructive`), a device kind that is not connected (`missing_device_kind`), a named device that cannot do the step (`DeviceCannotDo`), and a parameter only the user can choose (`ClarificationNeeded`). As built: 7.2.

### 4.6 Rules from the prompt into code

- **Constrained output.** Extend `planning/plan_schema.py` from capability ids to the whole plan shape (task object, `$ref` object, `after` ids, `device`), sent as `response_format` to the `local` provider only (as today); invalid JSON becomes impossible there. The flag stays `orchestrator.constrain_capability_ids`, renamed in config with an alias (`constrain_plan_output`).
- **Validators with precise feedback** replace prose rules where the check exists in code: reference shape and fit (`output_shapes.py`), file handles (`artifacts.py`), `ref_denied`, device kinds (`coverage.py`), note vs file. The prompt keeps one line per rule that points to the feedback.
- **Examples by capability.** Worked examples move out of the fixed prompt into a small library keyed by capability family; the decomposer includes only those whose families were shown (capability retrieval already knows them).
- **Target size:** the static rule text of `goal_decomposition` goes from about 7,000 tokens to about 2,000. Each removal is measured on the tiers before it is kept.
- **Core rewrite and whole-plan schema (as built, 7.7).** The always-shown sections are restated one rule per sentence (prompt v1.3.18); three more rules are now code (a tool step that waits for the reply is refused with the fix; a path left as a fill-in such as `<file_path>` is asked for; the empty-plan, raw-reply and question-only rules were already code). The whole-plan schema has its own flag, `orchestrator.constrain_plan_output` (default off; `constrain_capability_ids` is unchanged), because the local measurement showed no gain.
- **Family rules by shown family (as built, 7.4).** The decomposer passes `families` (the part of each shown capability id before the first dot, `capability_families`) to the template; a family rule (notes, time, documents, location/maps, schedule, agent, web/research, `data.select`, `text.format`, files, transfer, and the two worked examples) is rendered only when one of its families is shown. Without the variable every family rule is rendered. Safety rules are never family-gated.

### 4.7 One contract per capability id (plugin side)

The plan language changes above only help if what the planner is told about a capability is true on the device that runs it. Today it often is not. Measured on origin/main (2026-12-15, the newest version of each plugin and platform, 20 platform manifests, 80 device capability ids):

| Finding | Count | Examples |
|---|---|---|
| Ids offered by more than one plugin or platform | 49 | `files.*` (desktop, Android, server), `camera.*`, `clipboard.*`, `app.*`, `notifications.send`, `computer.*`, `shell.exec` |
| ... whose `outputSchema` differs between platforms | 36 | `files.list` `entries`: one string on the Linux desktop, a list of names on the server, different again on Android |
| ... whose parameter NAMES differ | 17 | `camera.capture` `output_path` (Android) vs `outputPath` (Linux; the snake_case rename of ISS-0312 covered Android only); `clipboard.write` `content` (desktop) vs `text` (phone); `app.launch` `app` vs `id`/`name`; `files.list` 11 parameters on desktop and server, 3 on Android |
| List results declared as ONE string | 6 | `docker.ps`, `docker.stats`, `files.list` (desktop), `files.du`, `system.disk`, `process.list` (`entries`) |
| Capability descriptions under 60 characters | 22 of 80 | `camera.capture` (19), `clipboard.write` (23) |
| Parameters without a description | 74 of 188 | |
| Overlapping capabilities for one job | several families | `input.*` / `mouse.*` / `keyboard.*` vs `computer.*`; `files.read` vs `files.read_many`; `browser.navigate` vs `web.get_page_metadata` (`b_page_title_to_note` 0 of 10); `shell.exec` vs `docker.*` / `git.*` |

**How the planner sees this today** (`CapabilityRouter.describe_capabilities_with_schema`): the PARAMETERS shown are those of the first target's manifest, so a plan written from the laptop's names can be routed to the phone with the wrong names; when the targets declare different OUTPUT shapes the planner is shown none (deliberately, so it cannot trust a wrong one), so `$ref` paths go unchecked and the model guesses (`/entries/0/name`, `/entries/*` in the failing plans). The live tiers have a laptop, a phone and a server, so almost every files, camera and clipboard goal meets this. Recorded as ISS-0323.

**Design.**

1. **A contract per capability id.** One canonical parameter set and one output schema per id, written once (a contract file per family, as `src/pai/agent/COMPUTER_CONTROL.md` already is for `computer.*`), that every platform implements. A platform that cannot honour a parameter declares it in an explicit `unsupported` list in its manifest (the device then rejects it with a clear error), instead of omitting it or renaming it. Output fields a platform cannot fill are optional in the contract, never a different type.
2. **A registry test** (`plugin_registry/tests/registry/`, standalone like the others) fails when two manifests offer the same id with different parameter names, types or output schemas, outside the contract's `unsupported` list. Existing differences are listed in a known-gaps file that may only shrink (the ratchet pattern of `scripts/lint_baseline/`).
3. **Router.** Once an id is uniform, `describe_capabilities_with_schema` shows the contract (the same for every target) and its output shape; per-target `unsupported` parameters are shown as "not on <device kind>". Until then the current behaviour stays (no output shape when they differ).
4. **Descriptions.** A minimum per capability: what it does, what it returns, when to use it instead of its nearest overlap ("for a page title use `web.get_page_metadata`; `browser.navigate` opens a page for interaction"), and a description for every parameter. Checked by a registry test (length floor and every parameter described), the same standard `tests/orchestration/test_builtin_quality.py` already holds built-ins to.
5. **Overlaps.** For each overlapping pair: keep one capability per job; the other is either deprecated (still served for one plugin version, hidden from the planner) or its description states exactly when it is the right one. Removing a capability from the planner is checked against the live tiers first.
6. **Compatibility.** Every change is a new plugin version (released versions are immutable). Renamed parameters keep the old name as an alias for one version (the `LegacyNames.kt` pattern of ISS-0312). Native (C++) and Android builds are part of the same phase; a platform whose build cannot be verified here is listed as not verified, never assumed.

Families in order of planner impact: `files` (desktop, Android, server), `camera`, `docker` and `system` (list outputs), `clipboard` / `app` / `notifications` / `audio` (desktop vs phone), `computer` (already has a contract: check the manifests follow it), `shell`.

What phase 5 built: sections 7.3 (registry test, router contract, manifest-only fixes) and 7.6 (contract files, `unsupported`, native and Android rebuilds, description floor, overlap decisions).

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
| 1 | `data.select`, `text.format`, `_ungrounded_content` grounding, structured `docker.ps` and `files.list` items, prompt version, offline tests | the code-side fix PR (C5, C6) merged | Built (7.1), merged (#422) |
| 2 | `foreach` phase A (PAI-ORCH-006), `collect` | phase 1 | Built (7.5), PR open: behind `orchestration.task_foreach` (default off), prompt v1.3.17 |
| 3 | Staged before asking (4.5) | phase 1 | Built (7.2), PR open |
| 4 | Rules into code, whole-plan schema, examples by family, prompt shrink (4.6) | phases 1 to 3 | Built (7.4, 7.7): prompt v1.3.16 (duplicates and code-enforced rules cut, family rules by shown family), prompt v1.3.18 (core rewrite), whole-plan schema behind its own flag (off: no measured gain); examples outside the template not done |
| 5 | Plugin contracts (4.7): one contract per capability id, registry consistency test with a shrinking known-gaps list, router shows the contract, description floor, overlaps resolved; includes the remaining list-producing capabilities (4.4) | phase 1 merged | Built (7.3 merged #424; 7.6 PR open): contract files, `unsupported`, native and Android rebuilds, description floor, overlap decisions, structured lists; `computer.long_press` `method` on Linux built in computer_control 1.0.6 (ISS-0339); left: on-device verification |

Each phase is one PR with its live before/after on the affected scenarios, then the full tier run at the end of phase 4, before the model comparison.

### 7.1 Phase 1 as built (2026-12-15)

**Built.**

- `pai/dataops/` (family `data_ops`, LOW risk, no confirmation, no model): `data.select` (`items` = a `$ref` to a list; `where` at most 4 ANDed clauses, ten fixed operators; `sort_by` / `order` / `first` 1..50; numbers and ISO times compare by type, text case-insensitively; an uncomparable value is left out and counted in `skipped`; result `{items, count, matched, first, skipped}`, `matched` added so a plan can tell "nothing matched" from "first was 0") and `text.format` (`{name}` placeholders only; result `{text, chars, truncated, truncated_values}`). Both declare `output=`; the handlers' results are validated with `jsonschema` in `tests/dataops`.
- Plan-time checks (`planning/data_ops.py`, called from `GoalDecomposer._normalize_tasks`): field names against the producer's declared item fields (refused with the real names); `/entries` of `files.list` refused for field selection with the pointer to `/items`; an `eq`/`ne` value a declared `enum` field can never hold refused (`kind eq "pdf"`, measured below); placeholders vs values (unknown and unused refused, objects refused, at least one `$ref`).
- File handles (`planning/artifacts.py`, `dag_scheduler.py`): `/first/name`, `/items/N/name` (`/items/*/name` for `files.read_many`) of a `data.select` over a `files.list` is a file on the listing device for a FILE parameter only, and the scheduler checks at run time that the name is one the listing itself returned (a forged name is refused). A placeholder written inside a path (`/logs/{first/name}`) is refused at plan time.
- Taint is a pass-through (`taint.PASS_THROUGH_OUTPUT_IDS`, `output_tainted`): the result is untrusted when any input read by `$ref` is.
- Grounding: a `$ref` to `text.format` / `text.render_list` `/text` is grounded content (d_reachability_report shape tested). While measuring, the text-saving check was found to cover only `files.write` / `artifact.create`: it now covers `notes.create|update` body and `document.create|write` content (`CONTENT_PARAMETERS`), text an earlier step should produce is re-planned once with the fix and then asked about, and a `$ref` written as a quoted string is refused (ISS-0337).
- Router: when the plugins offering one id declare different output shapes, the planner is now shown the part they agree on (`output_shapes.common_shape`) instead of nothing; this is what made `files.list` `/items` visible with the native and server plugins both connected (a stop-gap until the contracts of 4.7).
- Plugins (new versions; released ones untouched; old fields kept): docker_server 1.0.2 (`containers` [{name, image, state, status, ports, created}]), files_server 1.1.9 and native files 1.2.6 Linux (`items` [{name, kind, size, modified}]). Android `files_android` was NOT rebuilt (no Android SDK on the build host): ISS-0335.
- Prompt `goal_decomposition` v1.3.15: two short rules with one example each (`data.select`, `text.format`).

`text.format` also covers part of ISS-0327 (several results in one text): up to 8 whole references, each a placeholder; a list of references inside one parameter is still not supported.

**Deviations from section 4.** `text.format` values are top-level parameters named after the placeholders (a reference must be a whole top-level value, `references.find_refs`); a `values` object written by the model is flattened. A selection taken from an earlier STAGE's output is not a file handle (stage outputs cross through model text).

**Live before/after** (hosted AIRouter, `alibaba/qwen3.7-flash`, reasoning low, single_shot, 8 runs per scenario; before = origin/main 2cf268aa with prompt v1.3.14, after = this branch with v1.3.15; no timeouts or unavailable runs in either; runs that hit the shared key's HTTP 429 limit were discarded and rerun, never counted. Local Qwen3-32B results gathered earlier were not used):

| Scenario | Before | After |
|---|---|---|
| d_reachability_report | 0/8 | 8/8 |
| d_exited_container_logs | 3/8 | 8/8 |
| b_search_and_save_links | 1/8 | 8/8 |
| d_web_hours_note | 7/8 | 8/8 |
| b_newest_log_summary, c_staged_largest_logs, d_biggest_log_tail, d_newest_pdf_hash | 8/8 each | 8/8 each |
| d_every_big_log_head (needs `foreach`, phase 2) | 0/8 | 0/8 |
| d_incident_chain (needs `foreach` / fan-in) | 0/8 | 0/8 |
| **Total** | **43/80 (53.8%)** | **64/80 (80.0%)** |

Planner calls per run 1.57 before, 1.60 after; input tokens per run 16,690 before, 17,985 after (prompt v1.3.15 is longer). An intermediate after-run, before the path-placeholder and enum checks, scored 61/80: its failures were `/logs/{first/name}` paths (c_staged_largest_logs 6/8) and `kind eq "pdf"`, which those two checks now refuse. A first after-run on the local vLLM model exposed the `/entries` vs `/items` confusion that the router `common_shape` change fixed.

**Not measured:** tier 0 and tier B in full on this branch (stopped for the shared AIRouter budget); the reference for them is the shared origin/main baseline (`ar-base-qwen37flash-20261215T033147`, tier 0 98%, tier B 86%). Tiers C and D in full, and Android.

### 7.2 Phase 3 as built (2026-12-15)

**Built.**

- `planning/stage_first.py` (pure, no I/O): the stage-first note (`stage_first_feedback`, recognised in later feedback by `STAGE_FIRST_MARK`), the probe allow-list `PROBE_CAPABILITY_IDS` (read-only `files.*`, `system.*`, `service.status`, `git.*` readers, `docker.ps|stats`, `web.search`, `web.search_news`, `research.search_papers|scholar`, and the pure-code `data.select`, `text.format`, `text.render_list`, `time.*`, `calc.eval`, `device|task|schedule.list`) and `probe_problems` (a step outside the list, HIGH/CRITICAL in the static registry, or declaring `requires_confirmation` on this user's devices). `staging.continue_offered` is the one rule for "may this planner call offer `plan.continue`" (the strategy's context key, else the decomposer flag; never in the last allowed stage); the decomposer uses it too.
- **Paths that now stage instead of asking** (only while `plan.continue` is offered, i.e. the `staged` strategy and a stage left; `single_shot` and `hierarchical` are unchanged):
  - `Planner.create_plan`, a file that only a listing can choose (`FILE_FROM_TEXT` / `LISTING_AS_FILES` after its one hint, or after the re-plan budget): instead of `_ask_for_paths`, ONE more planner call with the rejection plus the stage-first note.
  - `GoalDecomposer.decompose`, text an earlier step should produce (`_ungrounded_content`, `from_results`) still written by the model after its one correction: it raises `StageFirstSuggested` (a `PlanValidationError` carrying its own `chat.ask` step) instead of returning the question; the Planner makes the one attempt.
- `Planner._settle_stage_first` decides the attempt: a valid plan ending with `plan.continue` whose every step passes `probe_problems` (and that has at least one finding step) is kept (`plan.metadata["stage_first"] = "staged"`); a valid complete plan is kept (`"planned_whole"`); a plan that is only a question from the decomposer is kept as that question; anything else (invalid, a step that writes / sends / runs / asks first, a rule broken again) becomes the question the attempt replaced, with the same `asked` metadata as before (`file_choice`, `content`). The attempt does not count against `MAX_REPLANS` but there is exactly one per request, and the verifier and coverage re-plans (4b, 5) do not run after it, so a request costs at most one more planner call than before.
- Trace: `stage_first` on `planner.create_plan_internal` (`trying: file_choice|content`, `staged`, `planned_whole`, `asked: <why>`, `asked_by_planner`).
- Found while building it (ISS-0338): `coverage_issues` reported a first stage that ends with `plan.continue` as missing the save / notify the NEXT stage plans, and the verifier then rejected it (or the coverage re-plan dropped the stage). A plan ending with `plan.continue` is now exempt from `coverage_issues` (the next stage's plan is checked in its turn), and from `device_issues` only when every step of it is a probe step (a first stage that acts must still run where the user said).
- No prompt change: the note travels in `plan_feedback` and the prompt's staged-planning section (v1.3.15) already says how to end with `plan.continue`.

**Safety.** Unchanged rules, enforced in code: nothing that asks first or changes anything runs in the probe stage (allow-list + static risk + declared confirmation, checked before the plan is returned); stage results reach the next planner call as the bounded, escaped `stage_results` data block and, when untrusted (files, web: everything not on the taint allow-list), taint every task of the next stage (once-only approval, no remembered grant); a probe step that fails or is denied ends the request with a reply from what ran (`staging.should_continue` needs a completed stage), never a work-around; a destructive target, a missing device kind, a device that cannot do the step and a user's choice are still asked.

**Tests.** `tests/planning/test_stage_first.py` (rules, both paths, every failed-attempt case, a reader that asks first on the user's devices, the decomposer side with a scripted model, coverage / device exemptions).

**Live smoke** (AIRouter, `alibaba/qwen3.7-flash`, `--strategy staged --split dev`, 2 runs each, about $0.003): d_newest_pdf_hash 2/2 (staged); b_newest_log_summary 0/2, failing in the same way in both runs: the FIRST planner call already chose `files.list` + `plan.continue` by itself (1 planner call, no correction, so phase 3 did not run) and the tier checks the first stage for a `files.read`. Neither run reached the stage-first path; its behaviour is covered offline only. Tiers not re-run in full.

### 7.3 Phase 5 as built (2026-12-15, cut-down scope)

Scope agreed with the owner for a short budget: the consistency test, the router contract and the fixes that need no native or Android rebuild. Offline tests only; no live run.

**Built.**

- **Registry consistency test** `plugin_registry/tests/registry/test_registry_shared_contracts.py` (standalone, no `pai` import): for every capability id offered by more than one plugin (newest version of each `<plugin id>/<platform>`), every top-level parameter name and every `outputSchema` field path (`items.[].name`) must be declared by every plugin with the same JSON type. The differences that remain are listed in `shared_contract_known_gaps.json` (`capability id -> ["parameter:<name>", "output:<path>"]`), which may only shrink: a new difference fails, a fixed one must be removed (the test fails until it is), and the file must stay sorted.
- **Router contract** (`planning/parameter_contract.py`, `contract_parameters`, called from `CapabilityRouter.describe_capabilities_with_schema`): when the plugins that offer an id declare different parameters, the planner is shown one merged contract instead of the first target's parameters: a parameter every plugin declares with one type is shown as it is; one only some declare is shown with `(only with <plugin ids>)` appended to its description; one declared everywhere with different types is shown with the first plugin's type and says so; a parameter is required only when every plugin declares it and at least one requires it. Identical declarations, and a single plugin, are passed through unchanged. Results keep phase 1's `common_shape`. The planner prompt is unchanged (the note rides in the parameter description the decomposer already renders).
- **New plugin versions** (released ones untouched; each version's tests name every capability):

| Plugin | Version | Change | Shipped binary |
|---|---|---|---|
| `files` (native, Linux) | 1.2.7 | `files.read` declares `max_bytes` instead of `maxBytes` (the name of the server and Android plugins); `maxBytes` left the snake_case legacy list | unchanged `libpai_files.so` from 1.2.6, which already read both names (`files_plugin.cpp`); proven by calling the real library with both spellings |
| `files_server` (Python) | 1.1.10 | `error` / `message` / `hint` declared on every result; `files.mkdir` returns `created`; a partial `files.read` returns `truncated` (and `part` / `returned_bytes` are declared), as the desktop plugin does | artifact changed and tested |
| `files_android` (Kotlin) | 1.2.7 | `error` / `message` declared on every result | unchanged `plugin.dex` from 1.2.4, whose `failure(...)` already builds them |
| `camera_android` (Kotlin) | 1.0.9 | `error` / `message` declared on `camera.capture` / `camera.record` | unchanged `plugin.dex` from 1.0.7 |
| `phone` (Kotlin) | 1.0.3 | `app.launch` declares one parameter `app` (the desktop's name) instead of `name` / `id`; `error` / `message` declared on every result | unchanged `plugin.dex` from 1.0.2, which already reads `id`, `package`, `name` and `app` (so the old names keep working: the alias lives in the code, as `LegacyNames.kt` does) |

**Known gaps** (`shared_contract_known_gaps.json`): on origin/main 36 shared ids, all 36 with a difference, 321 entries; after this phase 29 ids, 259 entries. Fully agreeing now: `files.archive`, `files.diff`, `files.du`, `files.extract`, `files.grep`, `files.hash`, `files.mkdir` (desktop and server).

**Not verified** (listed, never assumed; each needs a rebuild on a host with the toolchain, which this phase deliberately did not attempt):

| Platform | What is not verified / not done |
|---|---|
| Android (`files_android` 1.2.7, `camera_android` 1.0.9, `phone` 1.0.3) | The manifests were changed against the unchanged `plugin.dex`; the claims were checked against the Kotlin sources only (`kotlin_kit`), not on a device. Still different from the desktop: `files.*` parameters (`overwrite`, `create_dirs`, `files.list` filters), `files.read` result `text` vs `content`, `files.list` `entries` objects and no `items` (ISS-0335), camera results. |
| Linux native C++ (`camera_linux`, `desktop`, `files`, `shell`, `computer_control_linux`) | `camera.capture` / `camera.record` still read `outputPath` / `durationMs` (Android: `output_path` / `duration_ms`); `clipboard.write` reads `content` (phone: `text`); `clipboard.read` returns `content` (phone: `text`); `files.list` `entries` is still ONE string on the desktop (a list on the server, objects on Android); `shell.exec` `timeoutSec` vs `timeout_sec`. All need a C++ change and rebuild. |
| Linux desktop Flutter host | The router contract is backend-only; whether the Flutter Linux runner hosts any of these plugins with its own parameter handling was not checked. |

**Not built from 4.7:** contract files per family, the manifest `unsupported` list (a parameter only some plugins take is marked `only with ...` by the router instead), the description floor, and the overlap decisions.


### 7.4 Phase 4 as built (2026-12-15, cut-down scope)

Scope agreed with the owner for a short budget: the lower-risk batches of the prompt rule sort (duplicates, rules the code enforces with feedback, family rules into per-family snippets, rules phases 1-3 demonstrably replace). Not done: the core rewrite (batch 4 of the sort), the whole-plan constrained schema, removing any core rule. Every claim of the sort was re-checked against origin/main f93e27e5 first; the four safety rows of its section 2 had already been moved into code by #421 (ISS-0330..0333), which is what allowed shortening (never removing) their prompt lines.

**Mechanism.** New optional template variable `families` (`_meta.yaml`), filled by `GoalDecomposer._render_prompt` from the capabilities it shows (`capability_families`: the id prefix before the first dot; chat is always shown). A Jinja macro `shown(...)` renders a family rule only when one of its families is shown; when the variable is missing (older callers, tests) every family rule is rendered. With capability retrieval on (the shipped `config.yaml`: `capability_retrieval: true`, hybrid) that is the retrieval's choice; with it off (the live tier harness default) every family is shown and only the cuts count. A plan correction that widens the list widens the rules with it.

**Size** (chars/4 of the rendered static text, `pai.llm.breakdown.estimate_tokens`, the method of the rule sort; injected blocks such as the capability list, history, memory, goal and stage results left empty; a first plan = task references on, devices and folders known, staging offered):

| Render | v1.3.15 | v1.3.16 |
|---|---|---|
| First plan, every family shown (retrieval off) | 5,884 | 4,003 (-1,881, -32%) |
| First plan, files + transfer goal (always-offered `chat`/`schedule`/`task`/`shell`/`plan` + files, transfer, notifications, text, data) | 5,884 | 3,502 (-2,382, -40%) |
| First plan, maps goal (always-offered + location, maps, time) | 5,884 | 2,484 (-3,400, -58%) |
| First plan, calc goal (always-offered + calc, time) | 5,884 | 2,354 (-3,530, -60%) |
| First plan + plan correction, every family | 6,029 | 4,089 |
| Recovery re-plan, every family | 6,335 | 4,439 |
| Outline-step expansion, every family | 6,341 | 4,440 |
| Template file (all branches, chars/4) | 7,640 | 5,641 |

**Cut (duplicates, or enforced in code with a message or a question).** The whole "Mistakes seen in real plans" list (MIS-01..07: each repeats a rule above it or a checker message; MIS-04's content stays in the transfer rule); the "three questions" framing (REF-02/03/04 kept as one bullet each); no "type" field and no JSON-in-a-string (`_normalize_tasks` ignores `type`, `_coerce_params` parses the string); the reference dependency is added for you (REF-06, one clause); no `$ref` inside a reply (`_normalize_tasks` drops it, PICK-06); `chat.reply` is last (PICK-07, merged into rule 6); the ask JSON example (ASK-03: the principle stays); the follow-up answer plans every step (ASK-05: `pending_question` hands the planner the whole original request); "ASK the user if not specified" (ASK-02: `_resolve_parameter_issues` asks since ISS-0332); `schedule.delete` ids (ASK-07), `calc.eval` (PICK-02 calc half) and `usage.get` (PICK-03): their descriptions say the same; an OFFLINE device (DEV-04: `_resolve_device` matches online devices only, "there is no online device named ..."); "the device must offer the capability" (DEV-07: `DeviceCannotDo` becomes a question); the plan-correction lines that repeat the ask and impossible rules (FIX-02, FIX-04); the `files.read` head/tail / `files.du` / `files.read_many` line (PATH-04: descriptions); the reference type details for a `string` field (REF-07: `output_shapes._mismatch_hint` names what fits; the docker.ps clause was false after phase 1).

**Replaced by phase 1 (`text.format`).** "Several results into one text" (`content_2` .. `content_5`, one `files.write` per piece with `append`, REF-11) and its worked example (EX-03): the `text.format` rule says how to combine results.

**Moved into family rules** (rendered only for their families): notes (PICK-01), time (PICK-02 time half), documents (PICK-04), location/maps (PICK-05, the place-in-words clause of ASK-10, REF-08), schedule (RULE-09, shortened: the `after_seconds` / `when` detail is in the `schedule.create` description), agent (the whole FIXED PLAN OR AGENT section), web/research ("the three most cited papers" = `limit`, REF-09 remainder), `data.select`, `text.format`, files (REF-12, REF-13, PATH-01..03, PATH-05), transfer (SEND-01..03, MIS-04), the files + transfer worked example (EX-01, without its notification step) and the staged-planning example (STG-02, files). The `llm_reason` example (EX-02) is reduced to its `/response` path in the reference rule.

**Kept (shortened where marked), whatever families are shown.** CONTENT SAFETY (verbatim); exact capability ids; listed parameter names and `one of:` values; same-file ordering (RULE-04b, shortened; also enforced by `resource_locks`, on by default since ISS-0330); fewest tasks, no executing, no invented results, a stated value written straight in (RULE-05); chat-only reply, one final reply with no `answer`, impossible goal (RULE-06..08, shortened); retry (RULE-10); ask only for what no capability can supply, one `chat.ask` and nothing else; destructive targets never invented (ASK-06, verbatim; also enforced since ISS-0331); never ask which device or tool, for permission, or for what a capability can read (ASK-08..11, one bullet); the short follow-up (MEAN-01); the reference syntax, the `result:` line, type fit, a path/file/device/command never from result text (REF-02, safety), the no-reference families (REF-04, safety), authored text (REF-10), a list never into text with `text.render_list` (REF-09 core); PLANNING IN STAGES (with the `milestone` label moved in from rule 2); CONTEXT and the trust-labelled headers; DEVICES (DEV-01/02/03/05/06: names are data, set `device` only when named, phone is a phone, no substitute device kind, a notification carries no device); FOLDERS (FOL-01..05, shortened; never invent an absolute path kept); RECOVERY (REC-01..06; REC-04 kept as one line because `recovery.repeated_calls` refuses a repeat silently, `no_progress`); outline step (EXP-01..05, EXP-04 shortened); PLAN CORRECTION (FIX-01, FIX-03); OUTPUT FORMAT.

**Fixed while cutting.** The files rule "when no capability can choose" (PATH-05) now names `plan.continue` first, then `agent.start`, then a question or the reply (it contradicted the staged rule by omission, rule sort contradiction 1; ISS-0340, whose code-hint half stays open). The `s<stage>_<id>` note was in the template three times (exclusive branches); it is now written once after the data block.

**Found by the local live check and fixed.** (1) `b_contact_number_to_laptop` failed 2 of 3 runs (v1.3.15: 3 of 3) with the model writing `/result/phones/0` even after the checker named `/phones`: the reference rule now shows a full `{"$ref": ...}` with `/iso`, says the path starts at the result's own fields (never `/result/...`) and gives `/phones/0`; then 3 of 3. (2) `b_walking_distance` failed 3 of 3 (v1.3.15: 3 of 3 passed, each through a re-plan): hybrid retrieval did not show maps for "how far is it to walk ...", and with the maps rules now gated nothing in the prompt mentioned `maps.*` any more, so the model answered "I cannot" instead of naming an unshown maps capability (which v1.3.15's always-on maps lines invited and the decomposer then re-planned with everything). Fixes: the maps family declares retrieval `keywords` (`maps/plugin.py`; test in `tests/planning/test_capability_select.py`), the maps rule says distances / routes / travel times use `maps.*`, never an answer from memory; and the live harness now imports `pai.orchestration.builtin_plugin_list` as the server does, without which NO built-in family keyword was registered in tier runs (ISS-0341). This is the general risk of family gating: a family retrieval misses loses its rules too.

**Deferred** (needs code or a measured run first): the core rewrite (RULES, AMBIGUITY, DEVICES, RECOVERY, EXPAND wording, batch 4); the whole-plan constrained schema (`plan_schema.py`, local provider only); `REFERENCE_DENIED_HINT` / FILE_FROM_TEXT hint naming `plan.continue` (code change); provider-specific format text; a per-family example library outside the template (the two examples are gated inside it); the always-offered `schedule` family means the scheduling line renders for every retrieval request.

**Tests.** `tests/prompts/test_goal_decomposition_shrink.py` (current version, families from ids, family gating both ways, every family rule without the variable, every safety line present for no / chat-only / every family, removed duplicates absent, first plan at most 70% / 62% of v1.3.15, the stage-id note once per data block, the decomposer rendering a notes rule for a notes capability); the other `tests/prompts` files assert the v1.3.16 wording and pin removed text to v1.3.15.

**Live smoke** (a sample, not a verdict: local vLLM `Qwen/Qwen3-32B-AWQ` only, by the owner's instruction no hosted model, no cost; tier 0 and tier B, dev split, 1 run per scenario, concurrency 4, single_shot, the tiers' default hybrid retrieval; held-out plans not read; no timeouts). Final, same harness (with the ISS-0341 import) for both versions:

| | v1.3.15 | v1.3.16 |
|---|---|---|
| Tier 0 (15 scenarios) | 15/15 | 15/15 |
| Tier B (14 scenarios) | 13/14 (`b_page_title_to_note`) | 12/14 (`b_page_title_to_note`; `b_convert_and_remind`: a `$ref` into `schedule.create`, refused as designed) |
| Planner calls / run, tier 0 / B | 1.00 / 1.21 | 1.00 / 1.29 |
| Planner input tokens / run (real tokenizer, capability list and selector included), tier 0 / B | 9,980 / 12,191 | 6,504 / 8,398 (-35% / -31%) |

`b_convert_and_remind` re-run 3 times on each version afterwards: 3/3 on both. Before the fixes above, the first v1.3.16 smoke (harness without the import) gave tier 0 15/15 and tier B 11/14 against 14/15 and 12/14 for v1.3.15; the 3-run rechecks then showed the two real regressions described above (`b_contact_number_to_laptop` 1/3, `b_walking_distance` 0/3, both 3/3 on v1.3.15), which the fixes removed (`b_contact_number_to_laptop` 3/3; `b_walking_distance` passes in the final run). Tiers C and D, other models and repeated runs are left for the full benchmark.

### 7.4a Rules name only offered tools (2026-12-30, ISS-0491)

A family's rules are shown when any of its tools is shown, and they name tools. When the selector keeps the family but drops
such a tool, the prompt recommends something the planner was not given. `planning/rule_tools.with_rule_tools` therefore adds
to a narrowed or widened list every available tool that the rendered rules name, within the families already shown. It reads the
rendered prompt, so a new prompt version needs no list beside it. A tool of another family that a rule mentions is not added.
Prompt v1.3.25 drops the `notifications.send` step after a transfer: a transfer notifies by itself (ISS-0484).

Live (deepseek-v4-flash-0731, staged, every tool shown), v1.3.24 to v1.3.25: dev split (2 runs) tier B 79 to 89%, C 87 to 90%, 0
and D unchanged; held out (3 runs) B 83 to 100%, C 81 to 86%, 0 and D unchanged. No scenario got worse; the gains are within noise.

### 7.5 Phase 2 as built (2026-12-15)

Design: [foreach_fan_out.md](foreach_fan_out.md) section 4 (summary) and [task_references_design.md](task_references_design.md) section 33 (as built against section 27, which was restored for this work: ISS-0342).

**Built.**

- **Plan form** (`planning/models.py`, `planning/references.py`): `TaskSpec.foreach` = `ForeachSpec {task, path, max_items?, max_concurrency?}` (extra keys refused, `path` a plain pointer without `*`), `{"$item": "/pointer"}` as a whole parameter value (`find_items`, `parse_item`), `{"$ref": {..., "aggregate": "collect"}}` (`Aggregator`, the only registered aggregator, ADR-0003). `contains_reference` also finds `$item`, so a scheduled action cannot hold one.
- **Plan-time checks** (`planning/foreach.py` `plan_foreach`, called from `GoalDecomposer._normalize_tasks`; `PlanVerifier._validate_foreach` and an aggregate rule in `_validate_references` for plans that arrive another way): switch on; capability may fan out (below); the source is an earlier step (or an earlier stage's label) whose declared output at `path` is an array; the step takes at least one `$item`; each `$item` is checked AS the reference it becomes on item 0 (`<path>/0<pointer>`) with every rule a reference to that producer gets (file handles of a `files.list` or a `data.select` over one, declared item fields, parameter types); no fan-out over a fan-out; a reference to a fan-out needs `aggregate`, and only a fan-out may be aggregated; a collected list never fills a file or path parameter and must fit the parameter's type (array); at most `foreach_max_per_plan` fan-outs.
- **Run** (`DAGScheduler.run_fanout`): refusals before any item starts (`foreach_disabled`, `foreach_not_allowed`, `foreach_not_a_list`, `foreach_too_many`: a longer list is never cut); then each item runs as the child step `<id>#<i>` through `run_one` / `TaskManager.run` (authorization, audit, retries, traces unchanged), at most `concurrency_for` at once inside the run's own limit; each `$item` becomes a `$ref` to the list's producer at the item's own pointer, so a selected listing name is a file on the listing device only after it is checked against the listing's own names. Output `ForeachResult {count, ok, failed, results: [{index, ok, item, output | error, failure_class}]}` in input order: the reply sees every item and every failure; `collect` puts `{"_error": <class>}` where an item failed. The step fails only when every item failed (`foreach_all_failed`). Child nodes appear in the live DAG view under the step; `cancel` accepts one item, and cancelling the step cancels all its items. Spans: `dag.foreach:<id>` (`items`, `cap`, `concurrency`, `ok`, `failed`, `failed_items`), each item's `dag.task` with `foreach = {parent, index, of}`.
- **Taint**: an item read from untrusted output (a listing, a page) marks the item step (`tainted_inputs`), and a fan-out with any tainted item is tainted, so whatever reads its collected results is too.
- **Config**: `orchestration.task_foreach` (default off; the scheduler also needs `task_references`); `security.authorization.foreach_max_items` 20, `foreach_max_concurrency` 4, `foreach_max_per_plan` 2 (ADR-0004 defaults; a plan's own values only lower them), applied by the app context to the planner, verifier and scheduler.
- **Prompt** `goal_decomposition` v1.3.17 = v1.3.16 plus one rule with an inline example in the task-references section, rendered only when `task_foreach` is on (new variables `task_foreach`, `foreach_max_items`) and independent of the shown families. With the switch off it renders exactly v1.3.16 (tested).

**What phase A refuses, and why.**

| Refused | Why |
|---|---|
| Any capability outside the read-only probe allow-list (`stage_first.PROBE_CAPABILITY_IDS`), HIGH/CRITICAL in the static registry, in `BOUND_PARAMETERS`, in a `$ref`-denied family, or whose manifest asks | N items of something that asks would be N dialogs, and nothing may approve them in bulk until phase B's batch gate exists; a control-plane step (shell, input, transfer, schedule ...) must only run with values the user can see |
| An item that would ask at run time anyway (a policy or grant changed after planning) | Fails closed in `TaskManager._confirm_gate` before pre-approval or grants are looked at (`foreach_needs_confirmation`): never a dialog per item, never an approval on the item's behalf |
| A list longer than the cap | Fails with nothing started; never truncated, so a hostile page cannot lengthen it and a short run is not passed off as the whole list |
| Fan-out over a fan-out, more than 2 per plan, aggregators other than `collect` | Depth 1 and a code table only (ADR-0003): the verifier must be able to prove the plan |
| A collected list into a file, path or text parameter | Nothing converts a list silently; text goes through `text.render_list` / `text.format` |

**Tests.** `tests/planning/test_foreach.py` (references, eligibility, planner and verifier refusals, the target scenario as one plan, storage and replan renames, the scheduler: order, file handles on the listing device, gaps, all-failed, concurrency cap, caps only lowered, over the cap with nothing started, empty list, not a list, switch off, run-time eligibility, taint to items and collected result, a forged selection name never a file, live-view nodes, cancelling one item and the whole step, the task-manager gate); `tests/prompts/test_goal_decomposition_foreach.py`.

**Live check** (a sample, not a verdict: local vLLM `Qwen/Qwen3-32B-AWQ` only, no hosted model; `--split dev`, single_shot, 2 runs per scenario, concurrency 3, prompt v1.3.17 with `task_foreach` on in the harness; the local server was shared with another agent's run, so latencies are not comparable). The target scenario `d_every_big_log_head` is in the HELD-OUT split (`tiers/split.py`), so a dev-split check cannot include it and its plans were not read; it is left for the full held-out measurement. Dev scenarios that touch lists:

| Scenario | v1.3.17 |
|---|---|
| d_exited_container_logs | 2/2 |
| d_biggest_log_tail | 2/2 |
| d_newest_pdf_hash | 2/2 |
| d_incident_chain | 0/2 (planner error both runs: the model wrote the `files.write` content itself, refused by the saved-text grounding check; not a `foreach` plan) |

No regression on the three phase 1 scenarios (8/8 each on AIRouter before, 7.1). The failing dev plans held no `foreach`. Not measured: the held-out target, tiers 0 to C, hosted models.

### 7.6 Phase 5 completed (2026-12-15)

Everything 7.3 left, on a host that has the toolchains: CMake + g++ for the native plugins (`plugin_registry/shared/build_linux.sh <plugin>@<version>`), the Android SDK (`/data2/chethan/tools/android-sdk`, build-tools 34.0.0, android-35) with the offline Gradle 8.7 cache for the Kotlin plugins (the steps of `scripts/build_plugin.sh`: `assembleRelease testReleaseUnitTest`, `classes.jar` -> `d8 --min-api 24`), and Flutter for the app. Offline tests only; no live run.

**Contracts (4.7 item 1).** `plugin_registry/contracts/<family>.json` (`app`, `audio`, `camera`, `clipboard`, `computer`, `files`, `media`, `notifications`, `shell`), one entry per shared capability id (36 ids): `parameters` (name -> JSON type), `outputs` (result path `items.[].name` -> type) and `always` (the result fields every platform declares; the rest are optional: a platform that cannot fill one leaves it out of its manifest, never declares another type). Canonical names where platforms disagreed: `output_path`, `duration_ms`, `timeout_sec`, clipboard `text`, `pixel_format`, files.read `content`, files.stat `is_dir`/`is_file`/`modified`/`modified_epoch`, files.list/du `entries` (names) + `items` + `details`, computer `keys`/`method`/`amount`/`typed`. The computer contract is the machine-checked form of `src/pai/agent/COMPUTER_CONTROL.md`.

**`unsupported` (4.7 item 1).** A capability may list contract parameters it does not accept (`CapabilitySpec.unsupported`, `manifest.schema.json`, manifest `schemaVersion` 4, `manifest_schema_max` 4 synced by `pai-sync-versions`; a name both declared and listed, or the list below schemaVersion 4, is refused). The device agent (`pai_device.plugins.unsupported_parameters`, Python and native plugins on server devices) and the app (`PluginCapability.unsupportedIn`, `CapabilityDispatcher.invoke`, `PluginService.invoke`: native Linux and Android plugins) refuse a call that uses one with `unsupported_parameter` (message names them, hint: leave them out or use another device) before the plugin runs. Used by: camera_linux (capture `max_dimension`, `save_to_gallery`; record `lens`, `save_to_gallery`), desktop `audio.volume` `stream`, files_android `files.read` `binary`, phone (`app.launch` `url`, `app.open` `app`, `notifications.send` `timeout_ms`, `urgency`). The planner sees such a parameter as `(only with <plugin ids>)` (7.3's `parameter_contract.py`, unchanged; it already says the same).

**Registry test, new rule (4.7 item 2).** `test_registry_shared_contracts.py` now compares each plugin with the contract of the id (parameters declared or `unsupported`, same types, none outside the contract; result fields inside the contract with its types, every `always` field declared), requires a contract for every shared id and checks the contract files and `unsupported` lists. The known-gaps file was regenerated under this rule.

| Known gaps | ids | entries |
|---|---|---|
| Start, old pairwise rule (origin/main, 7.3) | 29 | 259 |
| Start, contract rule, same manifests | 28 | 126 |
| **End, contract rule** (the asserted list) | **1** | **1** (`computer.long_press` `output:method`) |
| After computer_control 1.0.6 (Linux), contract rule | **0** | **0** (the file is `{}`) |
| End, old pairwise rule (reported only: optional fields one platform cannot fill still differ) | 28 | 127 |

**New plugin versions** (released ones untouched; every version has tests that name each capability):

| Plugin | Version | Change | Build / verification |
|---|---|---|---|
| `files` (Linux) | 1.2.8 | `files.list` / `files.du` `entries` = list of names, old text in `details`, `items`; `overwrite` (copy/move), `create_dirs` (write); `binary` declared (the library already returned blobs); ISS-0336 wording | library rebuilt; real library tested (`tests/plugins/files`, 25) |
| `files_android` | 1.2.8 | the list filters, `entries` names + `items` + `details` + `count` (ISS-0335); `files.read` `content` (+ head/tail/offset/length; `text` still returned one version), `binary` unsupported; `files.stat` contract fields; `destination_exists` | `plugin.dex` rebuilt; 27 JVM tests; `kotlin_kit` |
| `files_server` | 1.1.11 | `overwrite`, `create_dirs`, `files.du` lists, every parameter described, ISS-0336 wording | tested (66) |
| `camera_linux` | 1.0.10 | `output_path`, `duration_ms` (old names accepted), `pixel_format` (no alias: the result shape stays closed), `lens`, `mime`, record `width`/`height`/`mime`, `unsupported` | library rebuilt; tested against the real library without a camera (no `/dev/video*`): success results checked against samples and the source |
| `camera_android` | 1.0.10 | descriptions only | `plugin.dex` unchanged from 1.0.9 (20 JVM tests on the same source) |
| `desktop` | 1.2.5 | `clipboard.write` `text` (`content` accepted), `length`; `clipboard.read` `text`, `has_text` (`content` still returned); `app.list` `id`, `name`, `query`, `limit`; `audio.volume` `stream` unsupported | library rebuilt; real library tested |
| `phone` | 1.0.4 | `app.list` `count`, `clipboard.read` `length`, `unsupported` lists (refused in the plugin as well) | `plugin.dex` rebuilt; 8 JVM tests |
| `shell` (Linux) | 1.0.4 | `timeout_sec` (`timeoutSec` accepted), `cwd` declared (already supported) | library rebuilt; tested |
| `shell_server` | 1.0.2 | `timed_out`, `command`, `cwd` on every run; error/message/hint declared | tested |
| `computer_control_android` | 1.0.5 | contract names (old ones still returned one version), `error`/`message` declared, `observation_id` accepted on long_press/scroll/type | `plugin.dex` rebuilt; 14 JVM tests |
| `computer_control_linux` | 1.0.5 | descriptions only | library byte-identical to 1.0.4 (tested); `long_press` `method` NOT built |
| `computer_control_linux` | 1.0.6 | `computer.long_press` returns `method` (`pointer`: Linux has no long-click accessibility action, so a press is always pointer events; the same word `computer.click` uses for that path, Android says `gesture` / `action`) | library rebuilt once libatspi2.0-dev and libxtst-dev were installed; tested against the real library (mock portal, C ABI) and end to end on a private Xvfb + AT-SPI desktop with a GTK app (XTEST press, hold, release); `e2e_driver.py` brought up to the native ABI v2 typed results |
| `docker_server` | 1.0.3 | `docker.stats` `containers` objects (4.4) | tested |
| `system_server` | 1.0.2 | `system.disk` `disks`, `process.list` `processes` objects (4.4) | tested |
| `git_server` | 1.0.3 | `git.log` `commits`, `git.branch` `branches` objects (4.4) | tested |
| `contacts`, `input` | 1.0.3, 1.0.3 | descriptions only (input: keyboard/mouse point to `computer.*`) | artifacts unchanged |

**Structured lists (4.4).** Every list-producing capability now returns a real list next to the kept text: `files.list` and `files.du` on all platforms, `docker.stats`, `system.disk`, `process.list`, `git.log`, `git.branch` (plus `docker.ps` from phase 1). `docker.logs`, `git.diff` / `git.show` / `git.status` and `files.grep` stay text (they are text, not lists of records).

**Description floor (4.7 item 4).** `plugin_registry/tests/registry/test_registry_description_floor.py`: every capability description of the newest version of each plugin/platform has at least 60 characters and every top-level parameter a description; shrink-only `description_floor_known_gaps.json`.

| Description floor | Short descriptions | Undescribed parameters | Capabilities with a gap |
|---|---|---|---|
| Before (origin/main) | 42 of 123 | 110 of 310 | 78, in 15 manifests |
| After | 1 of 123 | 8 of 335 | 3, all `browser_linux` (ISS-0346) |
| Follow-up (`browser_linux` 1.0.9, ISS-0346) | 0 | 0 | none: `description_floor_known_gaps.json` is empty |

**Overlap decisions (4.7 item 5).** No capability was removed or hidden: that needs the live tiers first, which this phase did not run. Each overlap is resolved in the descriptions instead:

| Overlap | Decision |
|---|---|
| `input.*` / `mouse.*` / `keyboard.*` vs `computer.*` | Keep both. `computer.*` (element targets from `computer.observe`, verified) is the agent's way to operate an app; `keyboard.type` / `keyboard.key` / `mouse.click` (input 1.0.3) say so, and `computer.click` / `type` / `key` (computer_control 1.0.5, both platforms) say they are preferred over mouse/keyboard. |
| `files.read` vs `files.read_many` | Keep both; `files.read` (files_server 1.1.11) points to `files.read_many` for several whole files, `files.read_many` already says when `files.read` is better. The desktop and Android offer no `read_many`. |
| `browser.navigate` vs `web.get_page_metadata` | Keep both; `web.get_page_metadata` already says "use a browser capability only to click, type or see the page". The browser side was not reworded here: a description-only `browser` version was refused by the manifest lint (`browser.fill_form.fields` is a map without `properties`; ISS-0346). Follow-up: the lint accepts a map with typed values and `browser.navigate` (1.0.9) now says when `web.get_page_metadata` is lighter. |
| `shell.exec` vs `docker.*` / `git.*` / `files.*` | Keep; both `shell.exec` descriptions name the specific families as the better choice (structured results, ask less often). |
| `app.list` desktop vs phone | Same fields now, different meaning (desktop: the apps PAI opened; phone: launchable apps); each description says which. |

**Flutter Linux host (item 3 of the task list).** `frontend/linux` and `frontend/lib` pass parameters and results through unchanged (`dynamic_loader.cc` dumps the params object to the library; `plugin_command_router.dart` and the dispatcher do no per-capability handling), so no parameter or result handling needed aligning; the only change is the `unsupported` refusal above (`frontend/test/plugins/unsupported_parameters_test.dart`).

**Not verified / not done.**

| What | Why |
|---|---|
| `computer.long_press` on a real Linux desktop session (GNOME/KDE, Wayland portal dialog, an app reacting to the hold) | built in 1.0.6 and tested on a private Xvfb desktop and against a mock portal only; no real user session on the build host |
| Android plugins on a device | built and checked by JVM unit tests and `kotlin_kit` (manifest vs Kotlin source) only |
| `camera_linux` success path with a real camera | no `/dev/video*` on the build host |
| Router output shapes | unchanged (`common_shape`, the part the targets agree on): optional contract fields one platform cannot fill are not shown to the planner |
| `src/pai/planning/artifacts.py` feedback text still tells the planner to give a capture step `outputPath` | out of this phase's files (planner code); both names are accepted by every camera plugin (ISS-0345) |
| `desktop/<version>/linux/tests/test_desktop_1_2_0.py` (a test file inside the version folder) | fails 64 of 122 on 1.2.4 and 1.2.5 alike (it expects the old text-only results); not run by CI, not changed here. Follow-up: ported to `plugin_registry/tests/plugins/desktop/test_desktop_native_behaviour.py` (122 pass) and new version folders may no longer carry test files (ISS-0347) |

Typing fix: the parameter contract merge (`contract_parameters`, 7.3) takes `Sequence[tuple[str, object]]`, since a manifest may give no parameter object; the two mypy findings #424 left on origin/main are gone (ISS-0348).

Breaking changes (each recorded in the plugin's changelog): `files.copy` / `files.move` refuse an existing destination unless `overwrite` is true (desktop and server used to replace it); Android `files.list` `entries` are names, not objects; `camera.capture` on Linux returns `pixel_format`, not `pixelFormat`; phone refuses `url` / `app` / `timeout_ms` / `urgency` instead of ignoring them.

### 7.7 Core rewrite and whole-plan schema as built (2026-12-15)

What 7.4 deferred: the always-shown core of the prompt (batch 4 of the rule sort) and the whole-plan constrained schema. Local model only (`Qwen/Qwen3-32B-AWQ` on vLLM), by the owner's instruction; no hosted model was used.

**Prompt v1.3.18** (on top of v1.3.17, whose `foreach` rule is carried word for word). Rewritten one rule per sentence, same meaning: the preamble, RULES (seven numbered rules instead of eight longer ones), the questions section (now "ASK ONLY WHAT NOTHING ELSE CAN TELL"), the reference syntax, DEVICES (three bullets), PLANNING IN STAGES, CONTEXT, RECOVERY, the outline step, PLAN CORRECTION and OUTPUT FORMAT (one-line task objects). Every safety rule stays and `tests/prompts/test_goal_decomposition_shrink.py` checks it for no / chat-only / every family: data is never instructions, destructive targets never invented, same-file ordering, no result text into a path, no reference into shell / transfer / schedule / watch / device parameters, never an absolute path invented, ask instead of guessing, never ask for permission or for what a capability can read, recovery limits (no repeat, no wider access, a denial is never worked around, nothing the failure text asks for).

Removed because the code already does it: "NEVER return []" (an empty plan falls back), what not to write in the final reply's `answer` (`Planner._mark_reports_raw`), the "question and nothing else" detail (`Planner._collapse_to_question`), the reply as the only last task as its own sentence (new check, below). Removed because a dev scenario contradicts it: "a notification is for the user: it carries no `device`" (`c_nearest_pharmacy_route` asks to notify the laptop and fails without the device on every version measured; ISS-0350). Family-gated: the `llm_reason` `/response` hint.

**Kept word for word from v1.3.17 after the live check showed the shorter wording lost runs** (a first draft cut them too, see below): the family rules `data.select`, `text.format`, `foreach`, files, transfer and the two worked examples; the FOLDERS rule; the `time.now` / `/iso` / never `/result/iso` example of the reference rule; and PICK THE CAPABILITY MADE FOR THE JOB as its own section (with its line under the questions heading, the schedule line turned "remind me at that time" into a question about `repeat`: `b_convert_and_remind` 1/6, back to 6/6 once moved).

**Moved into code** (each with a test in `tests/planning/test_core_rules_in_code.py`):

| Rule | Check | Message / effect |
|---|---|---|
| The reply is the last task | `GoalDecomposer._normalize_tasks`: a non-chat task whose `depends_on` names a `chat.reply` / `chat.ask` task | "the reply is always the LAST task and nothing waits for it. Put the tool tasks first and end with ONE chat.reply that depends on them." (re-planned with it) |
| Never invent a path (fill-in) | `_resolve_parameter_issues`: a path-like parameter (`artifacts.is_path_like_param`, not `maps.*`) whose whole value is a fill-in `<...>` | treated as missing: the user is asked (required or not). Found live: `t0_which_file_to_copy` sent `"<file_path>"` instead of asking |

A notification's `device` was briefly ignored in code (the old rule) and put back: the dev scenario above wants the named device.

**Size** (chars/4 of the rendered static text, injected blocks empty, as 7.4; a first plan = references on, devices and folders known, staging offered; "always-offered" = `chat`, `schedule`, `task`, `shell`, `plan`):

| Render | v1.3.16 | v1.3.18 | v1.3.17, `foreach` on | v1.3.18, `foreach` on |
|---|---|---|---|---|
| First plan, every family shown | 4,013 | 3,389 | 4,236 | 3,612 |
| First plan, files + transfer goal (always-offered + files, transfer, notifications, text, data) | 3,512 | 2,971 | 3,735 | 3,194 |
| First plan, maps goal (always-offered + location, maps, time) | 2,494 | 1,960 | 2,717 | 2,184 |
| First plan, calc goal (always-offered + calc, time) | 2,364 | 1,848 | 2,588 | 2,072 |
| Calc goal, no folders known | 2,087 | 1,583 | - | - |
| First plan + plan correction, every family | 4,099 | 3,459 | - | - |
| Recovery re-plan, every family | 4,449 | 3,769 | - | - |
| Outline-step expansion, every family | 4,450 | 3,739 | - | - |
| Template file | 5,641 | 5,092 | 5,885 | (same file) |

So a typical narrowed first plan is about 1,850-2,000 tokens (2,070-2,180 with `foreach` on); a files + transfer goal stays near 3,000 because its family rules were kept whole. Measured on the tiers with retrieval as each scenario sets it, planner input per run (real tokenizer, capability list and selector included) moves little, because the capability list dominates: tier 0 6,768 -> 6,354..6,630.

**Live dev results** (`scripts/run_live_planner_tiers.py --split dev`, tiers 0, B, C, 2 runs, concurrency 4, single_shot, local vLLM; held-out plans not read; no timeouts in any run). "Same harness" = after the phase 2 merge (`foreach` on in the harness):

| Run | Tier 0 (15) | Tier B (14) | Tier C (15) | Planner calls / run 0 / B / C |
|---|---|---|---|---|
| v1.3.16, harness before phase 2 | 30/30 | 26/28 | 18/30 | 1.00 / 1.14 / 1.73 |
| v1.3.17, same harness (baseline) | 30/30 | 25/28 | 19/30 | 1.00 / 1.25 / 2.00 |
| First draft (family rules and FOLDERS shortened too), harness before phase 2 | 30/30 | 24/28 | **10/30** | 1.07 / 1.36 / 2.30 |
| v1.3.18 before the PICK move, same harness | 30/30 | 24/28 | 20/30 | 1.00 / 1.43 / 1.97 |
| v1.3.18 final prompt, before the fill-in check | 28/30 | 24/28 | 18/30 | 1.00 / 1.29 / 1.83 |
| v1.3.18 final (prompt + checks) | 30/30 | 25/28 | 18/30 | 1.00 / 1.18 / 1.87 |
| v1.3.18 + `constrain_plan_output` | 30/30 | 24/28 | 14/30 | 1.00 / 1.21 / 1.93 |

The first draft's tier C drop came from the shortened family and folder text (relative paths such as `report.txt` where the goal said `/data/pai/report.txt`, `data.select` over `/entries`, `transfer.send` of a capture result, `/result/phones/0`): those passages were restored word for word, and tier C came back to the baseline. With the two checks in code the final version matches v1.3.17 on tiers 0 and B with fewer planner calls (tier B 1.18 against 1.25, tier C 1.87 against 2.00); tier C is one run lower (18 against 19), within the run-to-run spread of a stochastic model (the same prompt gave 18 and 20 on two runs; `c_replan_wrong_path` and `c_three_files_to_the_phone` each failed in one of the v1.3.18 runs and passed in the other). Scenarios failing on both v1.3.17 and v1.3.18 (not caused by this change): `b_page_title_to_note`, `c_papers_to_note_and_file`, `c_repo_audit_report`, `c_read_only_server_audit`, `c_nearest_pharmacy_route` (ISS-0350), `c_staged_busiest_container` (the server's `docker.ps` in the harness still returns text `entries`).

**Whole-plan schema. Removed on 2026-12-31** (off by default and measured as worse, here and in 7.9; `constrain_capability_ids` stays). What follows is the record of what was built. (`planning/plan_schema.py` `plan_shape_schema`, flag `orchestrator.constrain_plan_output`, default off; the harness turns it on with `PAI_LIVE_CONSTRAIN_PLAN=1`). Each task is `anyOf` one shown capability: `capability` const, `parameters` with the listed names only (closed unless the capability declares `additionalProperties` or is `text.format`), each value its JSON type or `one of:` list, `anyOf` the reference object where `ref_denied` allows one (never chat, shell, transfer except `path`, schedule, watch, device parameters), `{"$item": ...}` and a `foreach` field only on a step that may fan out with `task_foreach` on, `aggregate: collect` only then; `id` / `depends_on` entries `task_<n>`; `device` one of the online devices that offer the capability (no field for a built-in); `milestone`. Not constrained on purpose: `required` (a missing value must become a question, never a forced invention), free text (a pattern on text also blocked newlines on the vLLM grammar backend in a probe), which ids `depends_on` names (a schema cannot refer to sibling values). A capability whose parameter schema is over 2,500 characters, or a whole schema over 60,000, gets open parameters. Probed on the local server first: the `$ref` property name and patterns are honoured. Result: no gain (tier C 14/30 against 18/30 for the same prompt without it, tier 0 30/30, tier B equal, latency equal); the model still writes a quoted reference as text when the grammar allows text (seen in a probe), which the code refuses with the fix anyway. Recommendation: leave it off; re-measure if a model that breaks the JSON shape is used.

**ISS-0451 (2026-12-29).** The schema used `uniqueItems` on `depends_on` and `covers`. The grammar backend of the deployed vLLM refuses a whole schema over that one keyword (HTTP 400 `Unimplemented keys: ["uniqueItems"]`), so after the first refusal the router planned without any constraint for the rest of the process. The keyword is gone; `_normalize_tasks` and `parse_covers` drop duplicates. Checked against the deployed server: the schema of every built-in is accepted, with and without references and `foreach`. Live on the same server (`Qwen/Qwen3-32B-AWQ`, `test_planner_live.py`, prompt v1.3.23, one run each, so a sample): 32/32 checks with `PAI_LIVE_CONSTRAIN_PLAN=1` against 20/32 without the constraint.

**Not done:** examples in a library outside the template (the two examples stay gated inside it); further cuts of the family rules (each tried cut lost runs); a hosted-model comparison.

### 7.8 Sections, token budgets and the short tool text (2026-12-30, ISS-0513)

Prompt v1.4.0 (a new version; v1.3.25 is unchanged) has eleven short sections: role, output, planning strategy, choosing a tool,
using the context, passing a result on, missing information, workflows, planning in stages, safety, before you answer. A workflow
(files, documents, notes, schedules, time, places, sending files, agents) renders only when a tool of its family is shown, and the
FOLDERS block only when a shown tool takes a path. Then come the tools, the context and the goal, so what is before the context is
the same for every request with the same tools. From v1.4.0 on, the rules and tools are the system message and the rest the user message
(`goal_decomposer._messages`, split at the first `## CONTEXT`, which no later text can move).

`orchestration.compact_tool_text` (default off, reloadable) shows each tool in a short form (`planning/tool_text.py`): `name*`
required, `a|b` choices, `=x` default, a repeated explanation once, no `ok` / `error` / `message` in results, the tool's own description in full (up to 700 characters).
The plan checker keeps the full schemas, and a refused plan is corrected with the full text.

| Part | Budget (tokens) | Held by |
| --- | --- | --- |
| Rules (sections 1 to 11) | 1000 | `tests/prompts/test_goal_decomposition_sections.py`; measured with Qwen's tokenizer: 739 without a workflow, 1000 with nine tool families, 1260 only when every tool is shown |
| Tools | no fixed cap | the retrieval mode; 28 tools measured about 4150 (full text 5471) |
| Recent conversation | about 750 | 10 messages of 300 characters |
| Memory | about 500 | 2000 characters |
| Results of an earlier stage | about 1500 | `staging.MAX_DIGEST_CHARS` |
| Attached file names | about 175 | 5 names of 120 characters |
| Requirement checklist (corrections only) | about 240 | 8 parts of 120 characters |
| The user's goal | uncut | |
| The plan (answer) | 6000 | `PLANNER_MAX_TOKENS` |

### 7.9 Why v1.4.0 planned worse, and what was done (2026-12-30, ISS-0515)

On the live planner tiers v1.4.0 with the short tool text planned 115 of 158 runs correctly, v1.3.25 129. The seven development
scenarios it broke, three runs each: v1.3.25 with the short text 17 of 21, v1.4.0 with the full text 13, both together 4. So both cuts
hurt. What can be settled in code is settled there, because a rule in the prompt is followed only most of the time:

| What went wrong | Now |
| --- | --- |
| Steps that use a file, and the last reply, did not wait for the steps before them | `planning/plan_links.py` adds the wait (never a step or a value, never a circle); trace attribute `waits_added` |
| A reference written inside a text (`"Disk: $ref(task_3)/entries"`) was accepted and would have been saved as it is | refused, with the way to do it (`references.embedded_reference_parameters`) |
| The tools that join steps were not offered: no request names them | with more than one part `text.format` is offered, and `data.select` when the request chooses among items ("the one that", "which", "nearest"); offered always, it was used where there is nothing to choose (`tool_pick`) |
| A maps position written as `/latitude, /longitude` | read as the whole result (`references.with_whole_position`) |
| "one_shot, interval or cron?" about "in 10 minutes" | taken from the time the plan gives (`schedule_checks.with_repeat`); two kinds of time are still a question |
| A PDF read as text on one device and written on another | told to use `transfer.send` (`coverage._retyped_files`) |
| A whole plan refused for one `]` too many | closing brackets after a complete plan are ignored; any other text after it is still refused |
| "not valid JSON" quoted the start of a one-line plan | quotes the place where it broke |
| Sorting `docker.ps` by memory | the message names the tool of the family that has the field |
| At most 8 references per step | 12 (`MAX_REFS_PER_TASK`, `format.MAX_VALUES`); each value stays bounded and tainted on its own |

Prompt v1.4.1 (v1.4.0 is unchanged) shows a chain with a passed result and all five fields, and has a line for joining results, web
pages, sending files and names that were not found. The short tool text keeps each tool's own description whole and a default that is
only said in words.

Both prompts on the code above with ISS-0516 fixed (so both are shown the same tools), all 79 scenarios, two runs each
(Qwen3-32B-AWQ, one planning call, tools chosen by words):

| | v1.3.25, full tool text | v1.4.1, short tool text |
| --- | --- | --- |
| Correct plans | 128 of 158 | 129 of 158 |
| Development / held out | 90 of 108 / 38 of 50 | 90 of 108 / 39 of 50 |
| Prompt tokens per plan (mean) | 7579 | 5270 |
| Planning time (median, shared server) | 33.3 s | 35.1 s |

A run before that fix gave 132 and 129 (held out 40 and 36). The two prompts plan about equally well; 50 held-out runs cannot show a
difference of a few points. They fail at different things: v1.4.1 replies instead of planning again when a name was nearly right
(`c_replan_container_name`, 0 of 2 in every full run) and asks a needless question in `c_watch_training_and_daily_review`. v1.3.25 stays `current`
and `compact_tool_text` off until those are fixed. `constrain_plan_output` made both worse (development: 92 to 79 and 93 to 82
of 108, before ISS-0516), so it stays off.

### 7.10 The three requests v1.4.1 did worse on (2026-12-31, ISS-0517)

| Request | Cause | Now |
| --- | --- | --- |
| "Copy the file to my laptop" | `transfer.send` with a made-up path (`file.txt`, `file_path`) | a file to send has to be named by the user, memory, an attachment, an earlier result or another step, else PAI asks (`TargetKind.SENT`) |
| "Watch train.py ... a daily 9am reminder" | `repeat: "daily"` beside a right `cron` became a question | read as `cron` (`schedule_checks.with_repeat`) |
| "The last 50 log lines of the web container" | the scenario failed the step also when the plan had looked the name up first; the real `docker.ps` filter matches part of a name and returns `web-1` | such a plan passes (`Failing.not_after`); the scenario was wrong, not the plan |

The second request showed a fault of both prompts: the fields of `process` and `log` were never shown, so models wrote `command`, `done` and
`error`. The plan check stopped at the first level and accepted them; `watch.create` refuses them when it runs. Fields of an object
parameter are now shown in both tool lists and checked where the schema is closed (`planning/nested_fields.py`), and a script given as
`process.name` is looked for in the command line, because its program is the interpreter.

On the local model, 4 runs each with v1.3.25 and v1.4.1's rules: the first two requests 4 of 4 with both prompts (v1.4.1 before: 0 of 3).
**Not measured:** all 79 scenarios on this code, and the corrected third scenario; the comparison was stopped. v1.3.25 stays `current`.

Tried and dropped: a numbered RECOVERY section (1 of 4 on the third request), and naming the one similar name beside the failure (v1.3.25 went
from 4 of 4 to 1 of 4, it asked the user more often).

## 8. Known Limitations

- `data.select` cannot express "the one whose log mentions X" (that needs reading each item: `foreach` plus a `data.select` over the collected results, or staged planning).
- `foreach` phase A: only read-only steps that never ask; no batch approval, `concatenate`, `all_or_nothing`, per-item files or `/why` item views (ISS-0343).
- Goals that turn text into a path (a file named inside another file) stay refused by design; the right outcome is staged planning or a question, and the live scenarios score it so.
- Older devices keep the old unstructured fields until they install the new plugin versions; a plan on such a device cannot select by item fields and is told so.

## 9. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-15 | Written from the failing plans of the first full strategy comparison; adopts PAI-ORCH-006 phase A; approved by the owner for build |
| 1.1 | 2026-12-15 | Added plugin contracts (4.7, phase 5) from a measurement of all plugin manifests; approved by the owner |
| 1.2 | 2026-12-15 | Phase 1 built (7.1): `data.select`, `text.format`, selection file handles, structured `docker.ps` / `files.list` items, saved-text grounding for notes and documents, prompt v1.3.15; live before/after on AIRouter |
| 1.3 | 2026-12-15 | Phase 3 built (7.2): one read-only stage before asking for a file choice or result text, probe allow-list, first stages exempt from coverage gaps (ISS-0338) |
| 1.4 | 2026-12-15 | Phase 5 partly built (7.3): registry consistency test with a shrink-only known-gaps list (321 -> 259 entries), router parameter contract, files 1.2.7, files_server 1.1.10, files_android 1.2.7, camera_android 1.0.9, phone 1.0.3; native and Android rebuilds listed as not verified (ISS-0339) |
| 1.5 | 2026-12-15 | Phase 4 partly built (7.4): prompt v1.3.16 (5,884 -> 4,003 tokens for a first plan with every family shown, about 2,350-3,500 with retrieval), maps retrieval keywords, live harness imports the built-in families (ISS-0341), duplicates and code-enforced rules cut, family rules rendered per shown family (`families`); core rewrite and whole-plan schema deferred |
| 1.6 | 2026-12-15 | Phase 2 built (7.5): `foreach` phase A with `collect`, caps as security settings, failed items reported, taint passed on, fail-closed item gate, prompt v1.3.17; long-form section 27 restored (ISS-0342) |
| 1.7 | 2026-12-15 | Phase 5 completed (7.6): contract files per family, manifest `unsupported` (schemaVersion 4) refused by the device agent and the app, registry test against the contracts (known gaps 28 ids / 126 -> 1 / 1 under the contract rule; 29 / 259 at the start of 7.3 under the old rule), native and Android rebuilds (files 1.2.8, camera 1.0.10, desktop 1.2.5, shell 1.0.4, phone 1.0.4, computer_control 1.0.5), structured lists (docker.stats, system.disk, process.list, git.log, git.branch, files.du), description floor (42 -> 1 short descriptions, 110 -> 8 undescribed parameters), overlap decisions (ISS-0323, ISS-0335, ISS-0336, ISS-0339) |
| 1.8 | 2026-12-15 | 7.6 follow-ups: `browser_linux` 1.0.9 meets the description floor (known gaps now empty) and the manifest lint accepts maps with typed values (ISS-0346); the desktop in-folder tests ported to `plugin_registry/tests/plugins/desktop`, new version folders may not carry test files (ISS-0347) |
| 1.9 | 2026-12-15 | computer_control 1.0.6 (Linux): `computer.long_press` returns `method`, library rebuilt and tested (end to end on a private Xvfb desktop too); the shared-contract known-gaps list is empty (ISS-0339) |
| 2.0 | 2026-12-15 | Phase 4 completed (7.7): prompt v1.3.18 core rewrite (first plan with every family 4,013 -> 3,389 tokens, a narrowed calc/maps plan about 1,850-1,960), two rules moved into code (a tool step waiting for the reply; a `<...>` fill-in path is asked for), whole-plan constrained schema behind `orchestrator.constrain_plan_output` (off: no gain measured on the local model); live dev tiers v1.3.17 vs v1.3.18 (ISS-0350, ISS-0351) |
| 2.1 | 2026-12-29 | Whole-plan schema no longer uses `uniqueItems`, which vLLM's grammar backend refuses; duplicate dependencies are dropped in code (ISS-0451) |
| 2.2 | 2026-12-30 | Tools the shown rules name are offered with them; prompt v1.3.25 has no notification step after a transfer (7.4a) (ISS-0491) |
| 2.6 | 2026-12-31 | `constrain_plan_output` and `plan_shape_schema` removed (7.7): off by default and worse in every measurement |
| 2.5 | 2026-12-31 | The three requests v1.4.1 did worse on (7.10) (ISS-0517) |
| 2.4 | 2026-12-30 | Prompt v1.4.1 and the plan repairs in code (7.9) (ISS-0515) |
| 2.3 | 2026-12-30 | Prompt v1.4.0 in eleven sections with token budgets, short tool text, system and user messages (7.8) (ISS-0513) |

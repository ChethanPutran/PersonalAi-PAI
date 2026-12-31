<!-- Moved from docs/shell-script-planner-design.md on 2026-12-11 (see ADR-0005). The original text follows unchanged except for rewritten links. -->

# Shell-style script planner (future work)

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-013 |
| Module | [01 Orchestration](../../01_orchestration/README.md) |
| Design status | Superseded by [script_plans.md](script_plans.md) (PAI-ORCH-042) on 2026-12-31: Python instead of a shell |
| Implementation status | Not Started |
| Moved | 2026-12-11 from `docs/shell-script-planner-design.md` |

---

# Design: shell-style script planner (the LLM writes a restricted script, we compile it to the DAG)

Status: FUTURE WORK. Not scheduled; revisit only after the task data flow items in `TODO.md` are done (fan-out first). Nothing here is built. Companion to `design_docs/01_orchestration/dag_planner/task_references_design.md` (sections 4 to 27: `$ref`, taint, files, `foreach`).
Written against the code of Dec 2026. Statements about code I read are marked as such; the rest is marked (verify).

## 1. Idea

LLMs write shell pipelines fluently. Today the planner writes a JSON list of `TaskSpec`s, with `{"$ref": {...}}` for data flow
(`GoalDecomposer`, prompt `planning/goal_decomposition`, current version v1.3.1 when this was written). The idea: let the model write a
small shell-like **script** instead, and let OUR code turn it into the same `TaskSpec` DAG. Commands are not programs: each command is a
capability we already have (`cat` ~ `files.read`, `echo >` ~ `files.write`), and each device is a path (`/dev/<device>/...`).

```
goal -> LLM -> script text -> parser -> validator -> compiler -> List[TaskSpec] (with $ref, foreach) -> existing PlanVerifier / DAGScheduler / TaskManager
```

Everything right of the compiler is unchanged: verification, authorization, confirmation from the manifest, taint, traces, retries.
This is a new FRONT-END for the planner, not a new execution engine.

## 2. Hard rule: parse, never run

- The script is NEVER passed to bash, `sh`, `subprocess` or `shell.exec`. It is text that our parser reads and turns into data.
- Shell syntax is borrowed; shell semantics are NOT. No word splitting, no globbing, no `$VAR` string expansion, no `eval`, no subshells,
  no background jobs, no here-doc expansion, no aliases, no functions. We define a strict subset (section 5); anything outside it is a
  validation error that is sent back to the model for a retry, exactly like a rejected JSON plan today.
- `shell.exec` stays what it is (a capability that asks every time, pinned to one command, not schedulable). It is not the executor of
  this script and is not reachable by any script construct other than being named like any other capability.

## 3. Goals and non-goals

Goals
1. The model expresses a multi-step plan (pipes, per-item loops, conditionals, cross-device copies) in a form it already knows well.
2. Compile to the existing IR, so all safety rules of `task_references_design.md` (section 9, 18, 23, 27) hold unchanged.
3. Show the user the whole plan up front as one readable script (a better approval and debugging surface than a list of JSON tasks).
4. Errors point at a script line (`metadata.source_line` on every compiled task, shown in traces and `/why`).

Non-goals (v1)
- Running arbitrary programs, installing tools, or giving the model a shell. The command set is exactly our capabilities plus a few
  pure built-in helpers (section 6.3).
- `while`, recursion, functions, background jobs, sourcing files, here-docs, process substitution, arithmetic.
- Replacing agents: a plan is written once up front. "Decide the next step from what I just saw" stays an agent job.
- Replacing the JSON planner. Both formats can coexist behind a switch (section 13); the JSON one stays the default until the script
  planner measures better (section 15).

## 4. Architecture

New package `src/pai/planning/script/` (stdlib only, no I/O, never raises on bad input: returns structured errors):

| Module | Job |
|---|---|
| `lexer.py`, `parser.py` | text -> AST of the allowed subset (own small recursive-descent parser) |
| `grammar.md` | the subset, the source of truth for the prompt and the tests |
| `commands.py` | command registry: command name -> capability id + argument schema + input/output kinds (section 6) |
| `devices.py` | `/dev/<device>/<path>` resolution against the user's devices (section 8) |
| `validate.py` | rules that are not syntax: caps, no partial interpolation, no-ref sinks, literal device, single assignment |
| `compile.py` | AST -> `List[TaskSpec]` (ids, `depends_on`, `$ref`, `foreach`, `aggregate`, `preferred_device`, `metadata.source_line`) |
| `errors.py` | stable error codes + plain messages for the model's retry (`script_unsupported_syntax`, `script_unknown_command`, ...) |

Wiring: a `ScriptPlanner` next to `GoalDecomposer` produces the same `List[TaskSpec]`, then the existing verifier and orchestrator take
over (exact integration point in `planning/planner.py` / `goal_decomposer.py`: verify). Capability retrieval (`capability_select.py`)
still decides which commands the model is SHOWN; the command registry is built from that same list, so the model can only name what it
was offered, and an unshown command is `script_unknown_command` (then the existing "re-plan with everything" fallback applies).

## 5. The language subset

Allowed (v1):

| Construct | Example | Meaning |
|---|---|---|
| command | `web.search "diffusion models"` | one task; args are literals or variables, one value each |
| flags | `files.read --path /dev/laptop/notes.md` | named parameter (`--name value`); positional only where the command defines it |
| pipe | `a \| b` | `b` takes `a`'s whole output as its declared input parameter (section 7) |
| assignment | `r=$(web.search "x")` | name a task; the name is single-assignment, immutable |
| substitution | `$(cmd)` / `$r` | whole-value reference to that task's output (maps to `$ref`) |
| projection | `pick '/results/*/url' <<< "$r"` | built-in helper, see 6.3 |
| redirect out | `... > /dev/laptop/x.md` | write the output to a file on that device (`files.write`) |
| redirect in | `cmd < /dev/laptop/x.md` / `<<< "$r"` | file / value as the command's input parameter |
| `for` | `for u in $(pick ...); do ...; done` | `foreach` (task-references-design section 27) |
| `&&`, `\|\|` | `a && b` | conditional edge (needs scheduler support, section 9) |
| newline, `;` | | sequencing (an edge only if data flows; otherwise independent, may run in parallel) |
| comment | `# note` | ignored |

Rejected with a clear message (the model sees the code and message and retries):
`while`/`until`, `function`, `case`, `if` (v1; maybe later), `&` (background), `( ... )` subshell, `{ ...; }` group, `` `...` `` backticks, `$((...))`,
`${var:-x}` parameter expansion, `<( )` process substitution, here-docs (`<<EOF`), globbing (`*.pdf`, `?`, `[a-z]`), brace expansion,
`~` expansion, `export`, `source`, `eval`, `exec`, `alias`, `trap`, any unknown command, any `$VAR` inside a larger word.

Hard limits (config, enforced by the validator AND again by the verifier): script length, commands per script, loop count (`foreach_max_items`
from task-references-design 27), pipeline depth, variable count, one `for` nesting level.

## 6. Commands

### 6.1 Names

Commands are capability ids as they are (`web.search`, `files.read`, `calc.eval`, `llm_reason`...): no translation table to keep in sync, and the
model already sees these names in the capability list. A SMALL fixed alias table gives the unix names the model reaches for by habit:

| Alias | Capability | Note |
|---|---|---|
| `cat PATH` | `files.read` | one path only (shell's `cat a b` is rejected) |
| `ls PATH` | `files.list` | |
| `cp SRC DST` | `files.copy`, or `transfer.send` when SRC and DST are on different devices | section 8 |
| `mv SRC DST` | `files.move` | |
| `echo TEXT > PATH` | `files.write` | `echo` itself only exists as the left side of a redirect |
| `grep PATTERN PATH` | `files.grep` | |
| `stat`, `sha256sum PATH` | `files.stat`, `files.hash` | |
| `date` | `time.now` | |

Aliases are data in `commands.py` (command, capability, argument mapping), covered by a test that every alias points at a registered
capability. Exact capability names above are the ones read in `planning/artifacts.py` (`FILE_PARAMETERS`); the others (verify).

### 6.2 Arguments

Each command declares, from its manifest parameter schema: positional order (optional), named flags, required/optional, type. The compiler checks
types with the same rules as `$ref` (`planning/references.py`, `output_shapes.py`). `--flag value` and positional both fill ONE parameter with ONE value:
a quoted string, a number, a boolean, a `/dev/...` path, a variable or a `$(...)`.

### 6.3 Pure built-in helpers (no model, no device, no side effects)

Needed because shell gets these from `jq`, `head`, `wc`; our outputs are structured values, not bytes. Each is a server-side built-in
(`BuiltinPlugin`, own family, risk LOW, `output=` declared, taint = trusted only when its input is):

| Helper | Does |
|---|---|
| `pick '/pointer'` | JSON Pointer read, with `*` wildcard (the projection proposed in the comparison): `/results/*/url` -> list of urls |
| `first N`, `count`, `join [SEP]` | list head, length, text join (`join` is also the `concatenate` aggregator) |
| `parse_json` | text -> JSON (explicit conversion; nothing converts implicitly) |
| `lines` | text -> list of lines |

No `awk`, `sed`, `sort -k`, `xargs`, `tee`: anything else is `script_unknown_command`. Adding a helper is a normal built-in change.

## 7. Data flow semantics (typed values, not bytes)

A pipe in shell passes bytes. Here every command returns the typed value its capability returns (`TaskValue` kinds: text, json, number,
boolean, list, file; task-references-design section 3). So:

- `a | b` compiles to `b.parameters[<declared input param>] = {"$ref": {"task": a, "path": ""}}` and `depends_on += [a]`. The command registry marks one
  parameter per command as its `stdin` parameter (e.g. `llm_reason.context`, `files.write.content`, `pick.value`). A command without one cannot be the right side of a
  pipe (`script_no_stdin`).
- `r=$(cmd)` names the task; `$r` is the whole value; a path is `pick`, never `$r.field`.
- A kind mismatch is a plan-time error, same as `reference_type_mismatch`; nothing is converted (`parse_json`/`lines` are explicit).
- **Whole-value rule.** A variable or `$(...)` must be a COMPLETE argument. `"Summary: $s"`, `"$a$b"`, `--text "x $(y)"` are `script_partial_interpolation`. This is the same
  rule as whole-value `$ref` (task-references-design section 4) and the main shell habit the model will have to unlearn. (Possible later relaxation: a registered
  `format "Summary: {}" $s` helper whose result is tainted if any input is; not v1.)
- `no-ref` sinks hold: a variable/substitution is rejected as the argument of `shell.*`, `input.*`, `keyboard.*`, `computer.*`, `transfer.*`, `agent.*`, `chat.*`,
  `schedule.*`, `watch.*`, any `BOUND_PARAMETERS` parameter, and any parameter that chooses a device (`ref_denied`, already enforced downstream; the validator reports it
  earlier with a line number).
- Taint is computed by the scheduler exactly as today; the script adds nothing and removes nothing.
- Size caps (64 KiB inline) and the empty-value rule of `resolve_parameters` apply to every substituted value.

## 8. Devices as paths: `/dev/<device>/<path>`

A path under `/dev/` names a device and a path ON that device:

```
cat  /dev/laptop/home/me/notes.md          # files.read, preferred_device = laptop, path = /home/me/notes.md
echo "hi" > /dev/server/data/pai/out.txt    # files.write on the server device
cp   /dev/phone/DCIM/a.jpg /dev/laptop/Downloads/   # transfer.send phone -> laptop (asks first, as every transfer does)
cp   /dev/laptop/a.txt /dev/laptop/b.txt            # files.copy on one device
```

Rules:
1. **The device segment is a literal in the script.** `/dev/$d/x`, `/dev/$(...)/x` and any path built from a value are `script_device_not_literal`
   (a device id is a destination; text from a tool result may never choose it; same reason device parameters are `no-ref`).
2. **Resolution** is by the user's device NAME or id against their own registered devices (`devices.py`; the model is shown the names it may use,
   like the capability list). Unknown or someone else's device: `script_unknown_device`, never a guess. Names that are ambiguous are rejected; the prompt shows unique slugs.
3. **Everything stays checked where it already is:** the device re-applies its own folder rules (Files plugin allowed/denied folders, symlinks, size caps), the owner's
   `allow_remote_invoke` switch applies unless the request comes from that device, the router still picks the device only through `preferred_device`, and the remote-access
   rules (`remote_access_denial`) are unchanged. `/dev/<device>` is a name, not a permission.
4. **Only files and transfers are paths.** `/dev/phone/camera` is NOT a thing. Reading must never be a disguised side effect: capabilities with side effects, privacy or cost
   (camera, screen, input, notifications, generation, `shell`) are named commands (`camera.capture --device phone`) so their risk, dialog and audit are explicit.
5. A real device path that itself starts with `/dev/` is `/dev/<device>/dev/...`: the first segment after `/dev/` is always the device.
6. `cp`/`mv` across devices compile to `transfer.send` (never an implicit copy); the FileStager rules of task-references-design sections 21 to 22 still decide staging when a
   later task reads a file that lives elsewhere.

## 9. Control flow

- **Sequencing.** Statements are in order for READING; execution order comes from data edges (`$ref` implies `depends_on`) plus explicit `;`-sequencing only when the
  model needs ordering without data flow: `a ; b` adds `b.depends_on += [a]` (decision: yes, sequential means ordered; independent statements on separate lines
  may run in parallel only if the script says so with a blank-line-separated block (open question 1)).
- **`for`** compiles to `foreach` (task-references-design section 27: cap, concurrency, `partial` failure policy, batch approval for capabilities that ask first).
  Semantic gap to say out loud: shell loops are SEQUENTIAL with shared mutable state; `foreach` children are CONCURRENT and isolated. The validator therefore forbids anything that
  depends on iteration order or shared state: assignment to an outer variable in the loop body, `>>` append to one file from every iteration, reading a variable the loop
  changes. The supported shape is "body per item, collect the results": `... done | join > file` (aggregate, then ONE write).
- **`&&` / `||`.** Today every task in a plan runs once its dependencies complete; there is no conditional edge. `a && b` needs a new scheduler feature (`run_if`:
  `completed`/`failed` of one dependency; a not-taken branch is `skipped` without failing the plan). Phase 3 (section 15). Until then they are rejected.
- Failure of a task skips its dependants as today (this IS shell's `&&` default for data-dependent steps).

## 10. Compilation

- Task ids are generated (`t1..tn`) in source order; the variable name and the 1-based source line go in `metadata` (`script_var`, `source_line`).
  `source_line` is shown in `dag.task` spans, the causal graph and `/why` ("t3, line 4: `files.write`...").
- `depends_on` is DERIVED (data edges and `;` ordering); the model never writes ids. The planner still must not set `requires_confirmation`: it is read from the
  manifest later (unchanged security rule).
- A compiled plan is passed through `GoalDecomposer._normalize_tasks`-equivalent checks and `PlanVerifier` (names from the existing code; verify the exact entry points) so a plan that
  came from a script gets precisely the same verification as one from JSON.
- Output is also kept as the canonical text (`plan.script`) and stored with the request so `/why`, the admin Traces page and replay can show the original script.

## 11. Security

The whole reason this is acceptable is that it adds a surface only BEFORE the existing controls.

1. Never executed (section 2). The parser is a pure function with hard input limits (length, nesting, tokens) and fuzz tests; it cannot touch the filesystem, network or
   environment, and it never calls `shlex`/`bashlex` semantics that expand anything.
2. The model still never sees values (unchanged): a script contains task names and literals; results flow through `$(...)` references resolved by the scheduler, so a web page cannot
   write script text. A script written from the goal alone is the only script there is (no second pass over tool output).
3. Whole-value substitution, `no-ref` sinks, taint, once-only approval for tainted values, confirmation shown with the real resolved values, per-device remote switches, device-side
   folder rules, `shell.exec` asks every time: all unchanged, because they live downstream of the compiler.
4. Literal device and literal capability: the model cannot pick a device or build a command name from data.
5. Caps are security controls (script size, commands, loop count, pipeline depth), checked in the validator and again at run time.
6. No new capability is created by the script layer: an alias is a mapping to an existing capability and goes through authorization as that capability. A test fails if an
   alias or helper names something that is not a registered capability, or one that is hard-denied (`SystemRestrictionsPolicy.BLOCKED`, CRITICAL risk).
7. Scripts cannot be scheduled with a substitution into a confirmation-requiring capability, for the same reason `$ref` cannot (`ScheduleValidator.preflight`); a scheduled
   one-shot action is JSON as today (v1).
8. Voice and agents: voice requests still never accept spoken confirmation; agents do not use the script planner (their loop is the ReAct one).
9. Prompt injection into the PLANNER prompt is unchanged (`PromptGuard`); the script is output of the model, validated as untrusted text before anything is built from it.
10. A rejected script is logged with the error code, never with values.

## 12. Comparison with the current JSON planner

| | JSON `TaskSpec` plan + `$ref` (today) | Script planner (this doc) |
|---|---|---|
| What the model writes | JSON with ids, `depends_on`, `{"$ref": {...}}` | a short shell-like script |
| Model fluency | good with a schema in the prompt; the `$ref`/`foreach` rules are new to it | very good for pipes and loops; but habits to unlearn (interpolation, globbing, `>>`) |
| Token cost | ids, repeated keys, `depends_on` lists | usually shorter (to be measured, not assumed) |
| Data flow | explicit `$ref` objects | pipes, `$(...)`, variables compile to the same `$ref` |
| Loops, conditionals | `foreach` (27); conditionals not available | `for` and `&&`/`||` in familiar form (conditionals need new scheduler code) |
| Cross-device files | `transfer.send` task + `files.*` with a device parameter | `/dev/<device>/...` paths in `cp`, `cat`, redirects |
| User-visible plan | task list | one readable script (and the task list) |
| Parser/validator code | JSON parse + normaliser (exists) | NEW: lexer, parser, validator, compiler, command registry |
| Failure modes | schema/`$ref` errors | syntax outside the subset (retry cost), shell semantics the model assumes (sequential loops, expansion) |
| Debug/maintenance | one format | two formats to keep in step; errors need script-line mapping |

Risk worth stating plainly: the model will often write more shell than the subset allows. The value of the whole idea is decided by the first-try
and after-retry compile rate, which is only known by measuring (section 15), not by this design.

## 13. Planner prompt and selection

- A NEW prompt id `planning/script_plan` (own folder, `_meta.yaml` with `id`, `current`, `variables`, `versions`), not a new version of `goal_decomposition`, because the OUTPUT
  format differs. It carries: the grammar summary, the alias table, the capability list as commands with their parameters and `result:` shapes (existing planner catalogue, already
  built by `describe_capabilities_with_schema`), the device names the user may use, the rejected constructs with the reason, and 3 worked examples.
  (Prompt rules from CLAUDE.md apply: new file, `_meta.yaml` versions/current, tests in `tests/prompts/`. `GoalDecomposer.initialize()` validates declared variables.)
- Config: `planning.format: json | script` (default `json`), `planning.script_max_chars`, `planning.script_max_commands`, `planning.script_retries` (default 2). Every key must exist in the
  `Config` model (`pai-validate-config`). Live reload is a later addition; the first version needs a restart.
- Retry: a rejected script returns `[{code, line, message}]` to the model (like the JSON planner's retry). After `script_retries` failures the request falls back to the JSON planner
  (when `format: script` is a preference, not a requirement), so a user is never left without a plan.
- The fast chat path (`fast_route.py`) is unaffected: chat-only turns never plan.

## 14. Observability

- `planner.script` span: `chars`, `commands`, `loops`, `errors` (codes), `retry`, `fallback_to_json`, `compile_ms`. Never the data, only the script text the model wrote (it is plan text; values
  are not in it).
- Every compiled task span gets `source_line`/`script_var`; `dag.task` inputs records are unchanged (param, from_task, path, kind, size, sha256).
- `/why` and the causal graph can say "line 4 failed". Admin Traces shows the original script next to the task graph.

## 15. Phases and how we decide

| Phase | Content | Behaviour change |
|---|---|---|
| 0 | Parser, validator, compiler for straight-line scripts (commands, pipes, `$(...)`, variables, redirects), command registry + alias table, `pick`/`join`/`count`/`first`/`parse_json`/`lines`; offline only, golden tests | none |
| 1 | `ScriptPlanner` in SHADOW mode: for each request the JSON planner still runs; the script planner also runs; compiled IR is compared (same capabilities and edges?) and metrics logged; the script plan is NOT executed | none |
| 2 | `/dev/<device>` paths (devices.py), `cp`/`mv` across devices -> `transfer.send` | flag |
| 3 | `for` -> `foreach` (needs task-references-design section 27 step A) | flag |
| 4 | Conditional edges (`run_if`) for `&&`/`||`; scheduler change | flag |
| 5 | Script planner becomes the default for goal classes where it measured better; JSON stays as fallback | config |

Decision metric (Phase 1 data, on a fixed corpus of real and synthetic goals, including the examples in the tests): compile rate on the first try and after retries, equivalence to the
JSON plan, planner tokens and latency, retries per request, rejected-construct histogram (tells us what to add to or teach in the prompt). If the compile rate after retries is not clearly above
the JSON planner's success rate at equal or lower cost, stop at Phase 1; the parser is then still useful as a plan viewer.

## 16. Worked examples

1. *Search, summarise each, save one report.*
```bash
r=$(web.search "diffusion models" )
for u in $(pick '/results/*/url' <<< "$r"); do
  web.fetch "$u" | llm_reason "Summarize"
done | join > /dev/laptop/Documents/report.md
```
Compiles to: `t1 web.search`; `t2 pick` (`$ref t1`); `t3 web.fetch` and `t4 llm_reason` as `foreach` over `t2` (`$item`, `max_items` capped, `partial`); `t5 join` (`aggregate: concatenate`
over `t4`); `t6 files.write` (device laptop, `content: $ref t5`; asks first; tainted, so once-only). Source lines are recorded on each task.

2. *Phone photo to the laptop.* `cp /dev/phone/DCIM/latest.jpg /dev/laptop/Downloads/` -> one `transfer.send` (asks first; each device applies its own folder rules).

3. *Rejected, with the message the model gets back.*
`for f in /dev/laptop/docs/*.pdf; do ...` -> `script_glob_not_supported (line 1): list the files with files.list /dev/laptop/docs and loop over $(pick '/entries/*' ...)`.
`echo "Result: $r" > /dev/laptop/x` -> `script_partial_interpolation (line 1): a variable must be the whole argument; write the value with files.write using $r as the content`.
`cat /dev/$d/x` -> `script_device_not_literal (line 1): the device must be written in the script, not computed`.

## 17. Alternatives considered

- **Keep JSON, add pipe/projection sugar only** (`$ref` path with `*`, `foreach`): far less code, no second format; does not give the user a readable script or the `/dev` naming. This is the baseline the
  script planner must beat. Section 27 and the `*` projection are the first steps of it and are useful either way.
- **A restricted Python DSL** (`ast.parse`, whitelisted nodes): easier and safer to parse than shell, equally fluent for the model, but Python semantics (types, f-strings, comprehensions) are a
  wider surface to forbid, and it loses the pipe/device-path idiom.
- **Run a sandboxed real shell** (container, seccomp): rejected. It gives up per-capability authorization, taint and approval-on-real-values, which are the properties of this system.
- **Use a third-party bash parser** (`bashlex`): parses full bash, so we would spend the effort rejecting 95 percent of it, and add a dependency in a security-critical path. Own small parser preferred (open question 3).

## 18. Test plan

- Parser: golden tests per construct; every rejected construct gives the right code and line; fuzz (random bytes, deep nesting, huge input) never raises, never hangs, stays within limits.
- Validator: partial interpolation, non-literal device, `no-ref` sinks (`shell.`, `transfer.`, device-choosing parameters), single assignment, loop state rules, caps.
- Compiler: pipes and substitution produce the same `TaskSpec`s as the equivalent hand-written JSON plan (equivalence fixtures in both directions); `foreach` and `aggregate` shapes; `source_line` on every task.
- Commands: every alias maps to a registered capability and to existing parameters; no alias or helper may name a hard-denied or CRITICAL capability; a manifest change that breaks an argument mapping fails the test.
- Devices: name/id resolution, someone else's device is "unknown", ambiguity rejected, `/dev/<device>/dev/x`, cross-device `cp` becomes `transfer.send` and asks.
- Security: a script cannot reach `shell.exec` by any construct other than naming the capability; scheduled script with a substitution into a confirm-required capability rejected; taint still forces once-only approval; nothing in `ScriptPlanner` imports `subprocess`/`os.system`/`shlex` for execution (static test).
- Planner: retry feeds back codes and lines; fallback to the JSON planner after N failures; prompt variables declared (`tests/prompts/`).
- Shadow mode: equivalence report is produced and never executed.

## 19. Open questions

1. Parallelism by layout: should independent statements always be allowed to run concurrently (like our DAG today) with `;` meaning "ordered", or should blank-line blocks mark parallel groups? Today's DAG semantics say "concurrent unless a dependency"; a script reads top-down as sequential, which is the shell reader's expectation. Pick one and teach it in the prompt.
2. Do we add `if` (a conditional on a task's value, e.g. `if [ "$(count <<< $r)" -gt 0 ]`) or only `&&`/`||` on success/failure? A value test needs a registered comparison helper, not `[ ]`.
3. Own parser or a vetted library? Recommendation: own, small, fuzzed (section 17).
4. Name of the command namespace: bare capability ids (`web.search`), or a prefix (`pai web.search`) to make clear it is not a real program? Bare ids are shorter; a prefix prevents any reader confusing it with a system command.
5. Should the confirmation dialog or the app plan preview show the script? Useful, but it means the app learns a new field (`plan.script`); the dialogs themselves stay per task, with real values.
6. Device naming: the exact slug rule (user-chosen device names can collide or contain spaces); must be decided before Phase 2.
7. Where `agent.start` fits: a script may START an agent (named like any capability, asks first); it may not CONTINUE a plan with the agent's later results.

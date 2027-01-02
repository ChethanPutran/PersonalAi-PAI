<!-- Moved from docs/task-references-design.md on 2026-12-11 (see ADR-0005). The original text follows unchanged except for rewritten links. -->

# Task-to-task references (long-form design)

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-011 |
| Module | [01 Orchestration](../../01_orchestration/README.md) |
| Design status | Approved for phases 0 to 3 and the `*` projection (sections 1 to 26, 28); section 27 (`foreach`) step A approved (PAI-ORCH-034), steps B to D Proposed |
| Implementation status | Implemented behind `orchestration.task_references` (**on by default since 2027-01-02**, owner's decision; off before) for the approved phases; `foreach` step A built behind `orchestration.task_foreach` (section 33), steps B to D Not Started. Summary and audit: [task_output_transfer.md](task_output_transfer.md) |
| Moved | 2026-12-11 from `docs/task-references-design.md` |

---

# Design: task-to-task references (passing outputs between tasks in a plan)

Status: Phase 0 (output descriptors) and Phase 1 (inline references) are implemented; see "Implementation notes" at the end. The rest is proposal. Written against the code at `voice-enabled-features` (Dec 2026).

## 1. Problem

A plan is a DAG of `TaskSpec`s. Today **`depends_on` only orders execution**; it does not move data.

What the code does now:

| Fact | Where |
|---|---|
| A task's parameters are fixed when the planner writes the plan (`TaskSpec.parameters`). | `planning/models.py` |
| `DAGScheduler.run_one` starts a task once its dependencies completed and passes only `task_spec` + context to `TaskManager.run`. No upstream output is injected. | `planning/dag_scheduler.py` |
| The one place outputs flow is the end: all tool results are collected (`all_results`) and given to the `chat.reply` task as a sanitised, boundary-wrapped data block. | `orchestration/orchestrator.py` (`_execute_plan`, `_chat_reply`) |
| `TaskResult.output` is `Any`. Manifests declare parameter JSON-schemas but **no output schema**. | `tasks/models.py`, plugin manifests |
| Moving a file between devices is a separate, explicit, approval-gated capability (`transfer.send`). | `transfer/` |
| Multi-step work that depends on earlier results is done by agents (`pai.agent`, ReAct loop), not by plans. | `agent/` |

So "search papers → summarise → save the summary" cannot be one plan: the `files.write` content does not exist when the planner writes the plan, and the planner is told never to invent results.

## 2. Goals and non-goals

Goals
1. A task can use another task's output as (part of) one of its parameters.
2. An output is **a typed value, not just text**: text, structured data, numbers, lists, **files** (including images, audio, archives) and large blobs.
3. Files stay files: never base64-inlined into a prompt or a parameter; they are passed as handles to bytes that live on a device or in a server-side store.
4. Every safety rule PAI has today still holds: authorization, `requires_confirmation` from the manifest, remembered-approval binding, remote-access switches, device-side folder rules, redaction, untrusted tool output.
5. The data flow is visible in the trace (and so in the causal graph, Step 1 of `pai.causal`).

Non-goals (v1)
- General expressions, conditionals, loops, or string templating (`{{ ... }}`). References are whole values, not a language.
- Automatic type conversion (file→text, text→number). The planner inserts an explicit step (`files.read`) when it wants one.
- Replacing agents. Agents remain the answer when the *next step* depends on judging a result.
- Automatic cross-device file copying (phase 3, behind approval).

## 3. The value model

A task output is normalised, once, by the executor-manager into a `TaskValue`:

```
TaskValue
  kind        text | json | number | boolean | list | file | binary | none
  value       the data itself          (kinds text/json/number/boolean/list; size-capped, see below)
  file        FileHandle               (kind file only)
  media_type  "text/plain", "image/jpeg", "application/pdf", ...   (optional)
  size_bytes  int
  sha256      hex                       (always for file; for others when spilled)
  producer    {task_id, capability, device_id, executor_id}
```

```
FileHandle
  artifact_id   opaque "art_<16 hex>"  (never a path; cannot be guessed or forged by the LLM)
  location      device:<device_id>  |  server           where the bytes are now
  path          only for location=device; stays server-side, never shown to the planner/LLM
  name, size_bytes, sha256, media_type
```

Rules
- **Inline vs spilled.** Text/json/list up to `inline_limit` (default 64 KiB) travel inline in the value. Larger ones are spilled to a server artifact (`location: server`, same handle shape) and referenced the same way. Nothing large is ever copied into a prompt, a parameter dict or a trace line.
- **Normalising existing outputs.** Plugins keep returning whatever they return. A normaliser maps it: `str` → text, raw `bytes` → binary (inline, small only), `dict`/`list` → json/list, `None` → none, and a plugin that wants `file` returns a small, documented shape (`{"_pai_file": {path, name, media_type}}`) which the *device agent* turns into a handle (it already knows the path and applies its own folder rules). Unknown shapes become `json`.
- **Declared outputs (optional, recommended).** Manifests gain `outputs`: a JSON-schema for the value plus `x-pai-kind`. Example: `camera.capture` → `{x-pai-kind: file, media_type: image/jpeg}`; `files.read` → `{kind: text}` (or `file` when `binary: true`); `web.search` → `{kind: json, schema: {results: [...]}}`. Declared outputs are what the verifier checks references against; undeclared ones are "unchecked" (allowed, warned).
- Manifest schema + Pydantic models change together (`manifest.schema.json` ↔ `manifest_models.py`, enforced by `tests/plugins/test_manifest_schema.py`); a released plugin version is immutable, so each plugin that adds `outputs` needs a new version (`scripts/bump_plugin.py`).

## 4. Reference syntax

The planner writes a reference **as a parameter value**, using an object, not a string:

```json
{
  "id": "task_3", "capability": "files.write",
  "depends_on": ["task_2"],
  "parameters": {
    "path": "/data/pai/summary.md",
    "content": {"$ref": {"task": "task_2", "path": "/text"}}
  }
}
```

- `task` – a task id in the same plan. A reference **implies** a dependency; the verifier adds it to `depends_on` if the planner forgot (never the reverse).
- `path` – optional JSON Pointer into the output (`/results/0/title`). Omitted = the whole value.
- A reference replaces the *entire* parameter value. No concatenation, no interpolation: this removes a whole class of injection and quoting bugs.
- The LLM never writes an `artifact_id`, a device path or a URL for an upstream file. It can only name `task` + `path`; the scheduler turns that into a handle.

Why not `"{{task_2.output}}"` strings: ambiguous types (is `"5"` a number?), invites partial interpolation of untrusted text into commands, and cannot carry a file.

## 5. Type compatibility

A reference is valid only if the producer's value kind fits the consumer's parameter schema:

| Consumer parameter declares | Accepts |
|---|---|
| `type: string` | text; json/number/boolean only via explicit `path` to a scalar |
| `type: object` / `array` / number / boolean | json/list/number/boolean with a matching schema |
| `x-pai-kind: file` (new) | `file` handle only |
| `x-pai-kind: text` on a `string` | text |

- **Files only go to file-typed parameters.** Today those are `path`-like strings (`files.write`/`transfer.send`'s `path`). Capabilities that should accept an upstream file declare `x-pai-kind: file` on that parameter (new manifest keyword; the device receives a local path, see 6). A file reference into a plain `string` parameter is rejected, so a path can never be smuggled into a command.
- No implicit conversion. File→text is `files.read`; text→file is `files.write`.
- Checked at **verify time** when both sides declare types, and again at **run time** against the actual value.

## 6. Files and other artifacts

Where the bytes live and who may touch them:

1. **Produced on a device** (camera photo, a log file, a build artifact): the device agent registers the file and returns a handle `location: device:<id>`. The bytes stay on the device. The handle carries `path` only server-side.
2. **Consumed on the same device**: the scheduler resolves the reference to the local path and sends it in the invoke frame. The device **re-applies its own rules** (Files plugin allowed folders, denied folders, symlink resolution, read-only, size caps) exactly as for any path. A handle grants no access by itself.
3. **Consumed on a different device or on the server** (e.g. photo on the phone → `llm`/`vision` on the server → file on the laptop): v1 **rejects** with a clear plan error (`reference_needs_transfer`) and the planner must insert `transfer.send` (explicit, approval-gated, folder-ruled, checksummed: unchanged). Phase 3 can let the scheduler stage the copy itself through the existing transfer relay, still after approval.
4. **Server artifacts** (spilled large text/json, server-produced files): `ArtifactStore`, per-user, 1 GiB per artifact (same as transfers), sha256 verified, **TTL** = the request's life + 30 min, deleted on completion/cancel/expiry, never listed outside the owner's requests, ids are `art_<16 hex>` (cannot be paths). It reuses the transfer relay's storage and chunking code rather than inventing a second one.
5. **Images and other media** are files with a `media_type`. Passing an image to a model is a *capability* that takes a file-typed parameter (a vision call), not text smuggling.

## 7. Runtime resolution

In `DAGScheduler.run_one`, **before** the task is handed to `TaskManager.run`:

1. For each parameter that is a `$ref`, look up the producer's `TaskValue` (kept in the run state next to `results`, keyed by spec id; the existing code already notes results are keyed by runtime task id vs spec id, so this map is by spec id).
2. Apply `path`, check kind vs parameter schema, enforce size caps.
3. Build **resolved parameters** (inline values, or a handle → local path for same-device files) and give *those* to the task.
4. Persist the resolved parameters on the runtime task on the first attempt. A **retry reuses them** (never re-resolves, so a retried write cannot silently change content). The idempotency key already includes `request_id:spec_id`; add a hash of the resolved inputs so a changed upstream value is not deduplicated away.
5. Record what was consumed (section 10).

Failures
- Upstream failed/skipped → downstream is skipped (unchanged behaviour).
- Upstream completed but the pointer or kind does not resolve → the **consumer fails** with `reference_unresolved` (message names task + path), it is not silently run with a missing value.
- Value over caps → `reference_too_large`.

## 8. Verification (`PlanVerifier`)

New checks, all before anything runs:
- referenced task exists, is not the consumer itself, and adding the implied edge creates no cycle (the existing cycle check runs after edges are added);
- pointer valid against the declared output schema, kind compatible with the parameter (section 5); undeclared output → warning `reference_unchecked`;
- a reference in a parameter the capability does not accept references for (section 9) → issue;
- plans from the LLM that contain anything resembling an artifact id/path where a `$ref` should be are rejected.

## 9. Security

This is the part that changes the threat model: today an upstream output reaches an LLM prompt (as untrusted data). With references it can reach **the parameters of a tool**, so injected text on a web page could try to become a shell command or a file path. Rules:

1. **Output stays untrusted data.** A reference moves data, it never becomes instructions to the planner. The planner sees only task ids and declared output *kinds/schemas*, never values.
2. **`requires_confirmation` is unchanged and still comes from the manifest, never from LLM output.** A plan with references is confirmed **after resolution**: the approval dialog shows the *resolved* values (and, for files, name/size/hash/destination), so the user approves what will actually happen. (Open item: confirm in `TaskManager` that confirmation is evaluated per run after parameters are final; if it is evaluated earlier, resolution moves before it.)
3. **Remembered approvals cannot cover a referenced value.** `consent.binding.BOUND_PARAMETERS` pins parameters (e.g. `shell.exec` pins `command`; `transfer.send` pins `path` + `to_device`). A pinned parameter that is a reference has no stable value to pin, so: either the approval is once-only, or the capability marks the parameter `x-pai-no-ref`.
4. **`x-pai-no-ref` sinks (v1 list):** `shell.exec.command`, any `input.*` text that types into another app, `transfer.send.to_device`, device ids, and any capability parameter that selects *where* something goes. These accept literals only.
5. **Taint.** Values produced from external content (web, file contents, emails, model text derived from them) are flagged `untrusted: true` on the `TaskValue`. A reference from an untrusted value into a HIGH-risk capability's parameter forces a once-only confirmation even if the user has a remembered approval for that capability.
6. **Schedules and voice.** A schedule cannot be approved by anyone (`ScheduleValidator.preflight`), so a scheduled plan with a reference into a confirmation-requiring capability is rejected at creation. Voice-origin requests still never accept spoken confirmation.
7. **Remote access.** Resolution does not bypass `allow_remote_invoke` / `allow_remote_install`: the consumer's device is authorised exactly as before, and the device re-checks.
8. **Files.** Folder rules are enforced per device on every read/write regardless of the handle; symlinks resolved first; sha256 checked on transfer/stage; handles are owner-scoped (another user's artifact = "not found"); `artifact_id` is opaque.
9. **Redaction/privacy.** Per-capability masks (`observability/sensitive.py`) apply to resolved parameters and outputs in traces. Traces record the reference (`task`, `path`), kind, size and **sha256 - never the value or file bytes**.
10. **Limits.** Max reference depth/pointer length, max references per plan, max inline size, max artifact size/count per user: all in config, enforced by the verifier and again at run time. Cycles are impossible (verifier + existing scheduler check).
11. **Agents.** Agents keep their loop; they do not get `$ref` (their next step sees results through the loop). `agent.*`, `chat.*`, `transfer.*` remain non-agent tools.

## 10. Observability and the causal graph

- `dag.task:*` spans gain `inputs`: `[{param, from_task, path, kind, size_bytes, sha256, untrusted}]` (no values).
- The task's `result` attribute gains the normalised `output` descriptor (kind, size, sha256, media_type; file name; no content).
- `pai.causal` maps each reference to a `data` node (the produced value) with `PRODUCED` (producer → data) and `CONSUMED` (data → consumer) edges, evidence `verified_dependency`. This is the real "consumed_from" lineage that was deliberately **not** invented before this feature exists. The Step-3 analyzer can then flag e.g. "consumer received an empty/zero-length upstream value" as an anomaly with a verified path to the failure.

## 11. Planner changes

- New prompt version `planning/goal_decomposition` v1.1.0 (versioning rules in CLAUDE.md: new file, `_meta.yaml` `versions` + `current`, update `tests/prompts`). It explains `$ref`, shows an example, lists each capability's declared output kind/shape, and keeps "do not invent results".
- The capability catalog given to the planner includes `outputs` (kind + schema only).
- Fast chat path and agents are unaffected.

## 12. Configuration

Behind `planning.task_references.enabled` (default **off**), plus `inline_limit_bytes`, `max_references_per_plan`, `artifact_ttl_minutes`, `artifact_max_bytes`. Every key must exist in the `Config` model (unknown keys are a startup error; `pai-validate-config`). Admin panel Settings shows them automatically.

## 13. Phases

| Phase | Content | Behaviour change |
|---|---|---|
| 0 | `TaskValue` normaliser, manifest `outputs`, trace `output` descriptors | none (observability only) |
| 1 | `$ref` for text/json/number/list within one plan, verifier, runtime resolution, confirm-after-resolve, `x-pai-no-ref`, taint, trace `inputs` | opt-in flag |
| 2 | File handles and server `ArtifactStore`; same-device file refs; `x-pai-kind: file`; first producers (`camera.capture`, `files.read binary`) | opt-in flag |
| 3 | Cross-device staging via the transfer relay (approval-gated); vision/media-consuming capabilities | opt-in flag |
| 4 | Optional sugar (templated text), agent-visible outputs schemas | later |

Phase 0 is safe to ship alone and already gives `pai.causal` better output data. Implemented as `pai.tasks.values.describe_output` (descriptor only: the value and any file path are never included; a capability whose output is declared sensitive reports only its kind) and written to traces as `output_descriptor` next to `result.output`.

## 14. Worked examples

1. *Search → summarise → save.* `web.search` (json) → `llm_reason {prompt: …, context: $ref task_1 /results}` (text) → `files.write {path: literal, content: $ref task_2 /text}`. `files.write` needs confirmation: the dialog shows the real content preview and path. Not remembered if the summary derives from web content (taint).
2. *Photo → describe.* `camera.capture` on the phone returns a `file` (image/jpeg) with handle on the phone → a vision capability with `x-pai-kind: file` on the server: different location, so v1 requires `transfer.send` first (approval); phase 3 stages it automatically.
3. *Log file → attach to ticket.* `files.read {binary: true}` returns a file handle on the server device; the next task on that same device takes it by local path, after the device's own folder check.
4. *Failure.* `web.search` returns `{results: []}`; `llm_reason` gets an empty list and replies "nothing found"; `files.write` receives empty text → `reference_unresolved`/empty-value anomaly is visible in the trace instead of a silent empty file.

## 15. Alternatives considered

- **Implicit data passing** (hand every dependency's result to every downstream task, like `chat.reply` gets today): leaks unrelated data into every tool, and can't carry files. Rejected.
- **String templating** (`{{task_2.output}}`): see section 4. Rejected for v1.
- **Only agents**: remains the right tool for "decide what to do with the result"; too slow/expensive for fixed pipelines and not plan-verifiable. Kept as the complement.
- **Device-only artifacts (no server store)**: simpler, but large text and server-produced files have nowhere to live. A server store that reuses the transfer relay is a small addition.

## 16. Test plan

- Unit: value normaliser (str/dict/list/None/odd shapes/file shape), pointer resolution, kind vs schema matrix, size caps, handle opacity.
- Verifier: missing task, self reference, implied edge + cycle, bad pointer, kind mismatch, `x-pai-no-ref`, invented artifact ids.
- Scheduler: resolution order, retry reuses resolved params, upstream failed ⇒ skipped, unresolved ⇒ consumer fails with the right code, idempotency key includes input hash.
- Security: confirmation shows resolved values; remembered approval does not cover a ref; tainted ref into HIGH-risk forces once-only; scheduled plan with ref into confirm-required capability rejected; voice never confirms; another user's artifact is "not found"; folder rules enforced on a handle path; trace contains hashes only.
- Files: same-device path; cross-device rejected in v1; sha256 mismatch; TTL cleanup; symlink escape.
- Causal: `inputs` become `data` nodes with `PRODUCED`/`CONSUMED` edges.
- Manifest schema parity test; prompt tests for v1.1.0.

## 17. Open questions

All four are settled:

1. **Answered (section 18):** confirmation runs after the references are resolved, so the dialog and the audit log see the real values.
2. **Answered by the design, not by `binary: true`:** a file never travels as an inline value. A producer's output is turned into a file handle (`planning/artifacts.py`, section 18 and 19) and only a file parameter accepts it.
3. **Done:** built-ins first (`calc.eval`, `time.*`), then device_info, location, files_server, files, browser, camera, contacts, phone, desktop, shell and screen (section 24). The rest is listed in `TODO.md`.
4. **Declared in code, default untrusted** (`planning/taint.py`, section 23); no manifest field, so no plugin version bump.

## 18. Implementation notes: Phase 1 (what is built, and where it differs from the sections above)

Code: `planning/references.py` (parse, rules, resolution), `GoalDecomposer._normalize_tasks` (planner), `PlanVerifier._validate_references`,
`DAGScheduler._resolve_task_references`, `observability/sensitive.referenced_parameters`, prompt `planning.goal_decomposition` v1.2.0.
Tests: `tests/planning/test_task_references.py`, `tests/prompts/test_goal_decomposition_task_references.py`.

- **Flag:** `orchestration.task_references` (built as default off, on since 2027-01-02), not `planning.task_references.enabled`, next to the other orchestrator flags. Off: the planner rejects
  a plan with a reference, the verifier reports it, and the scheduler fails a task that holds one (`references_disabled`) instead of running it with a literal object.
- **Open question 1 is answered:** `TaskManager.run` builds the runtime task from the spec it is given and runs the confirmation gate afterwards, so the
  scheduler resolves references into the spec just before `run`; authorization, the approval dialog (`confirmation_info(task)`) and the audit log see the real values.
- **Syntax and scope:** exactly `{"$ref": {"task": "<id>", "path": "/json/pointer"}}` as a whole top-level parameter value; nested references are rejected. Inline kinds only
  (text, json, number, boolean, list, 64 KiB max). Files, raw bytes, empty values and anything of the wrong declared type fail the consumer with a stable code
  (`reference_kind_unsupported`, `reference_unresolved`, `reference_too_large`, `reference_type_mismatch`); nothing is converted. A failed consumer skips its dependents.
- **Dependencies:** the planner adds the producer to `depends_on`; the scheduler also adds it if a plan from another source forgot to.
- **No-ref targets (section 9.4):** by capability family (`shell.`, `input.`, `keyboard.`, `computer.`, `transfer.`, `agent.`, `chat.`, `schedule.`, `watch.`) and
  everything in `consent.binding.BOUND_PARAMETERS`, plus parameters that choose a device. Enforced in the planner, the verifier and again at run time. This is a code
  list for now; a manifest keyword (`x-pai-no-ref`) can replace it later.
- **Schedules:** a scheduled action cannot hold a reference (`ScheduleValidator.preflight` denies it): there is no plan to read from.
- **Traces:** the consumer's `dag.task` span gets `inputs` (param, from_task, path, kind, size, sha256; never the value) and, while the task runs, the referenced
  parameter names show `***value from an earlier task***` in every span that masks parameters (a context variable, so it follows the task's own coroutines).
  The PRODUCER's output is still traced as it always was (masked only for capabilities that declare a sensitive result).
- **Not in Phase 1:** taint / "untrusted" tracking and forcing once-only approval for values derived from external content (section 9.5); declared output schemas, so the
  planner is told a task's output shape only where it is known (`llm_reason` returns `{"response": text}`) and otherwise to use `depends_on`; files and artifacts (Phase 2);
  verifier-time type checks (the declared parameter type is checked when the value exists).

## 19. Implementation notes: Phase 2 (part 1)

- `pai/planning/artifacts.py`: `PRODUCERS` (capability -> pointer to the device path in its output), `FILE_PARAMETERS` (consumer parameters that take a file), `FileHandle`. The scheduler builds a handle when a producer completes on a device (`TaskResult.device_id`, now set by `DeviceExecutor`).
- `{"$ref": {"task": "a"}}` (or `"path": "/path"`) into a file parameter resolves to the device-local path; the consumer is pinned to the producer's device (`preferred_device`, `metadata.file_refs`). `TaskManager.run` fails the task with `reference_needs_transfer` if the selector picked another device. Cross-device copies are Phase 3.
- A file goes only into file parameters (`reference_kind_unsupported` otherwise); path-like parameters (`path`, `source`, `destination`, ...) refuse text references (`reference_not_allowed`), so untrusted text cannot choose a file.
- Traces record `{param, from_task, kind: file, name, media_type}`; the path is never recorded.
- Deferred: `ArtifactStore`, the `x-pai-kind` manifest keyword, planner prompt guidance, `transfer.send` sources.

## 20. Implementation notes: Phase 2 (part 2)

- A manifest parameter with `x-pai-kind: file` is a file parameter (`CapabilityParameter.pai_kind`, schema keyword `x-pai-kind`; both changed together). `PluginManager` registers them at startup (`artifacts.load_manifest`) next to the `sensitive` rules; the code table `FILE_PARAMETERS` stays as the default for released plugins.
- `file_reference_problem(producer, consumer, param, pointer)` is the one plan-time rule, used by the planner and the verifier: a file goes only to file parameters, and file/path-like parameters take only files. The scheduler still re-checks with the real result.
- Prompt `goal_decomposition` v1.2.1 explains file references (shown only when `task_references` is on).
- Not done, on purpose: `ArtifactStore`. Nothing reads from it until a file has to be staged on another device (Phase 3); `transfer.*` stays a no-reference family.

## 21. Implementation notes: Phase 3 (part 1)

- Flag `orchestration.task_reference_file_staging` (needs `task_references`; off by default). Off: a file on another device than the task's still fails with `reference_needs_transfer`.
- On: the scheduler no longer refuses a pinned/other device; the router picks the device as usual (the producer's device is only preferred). `TaskManager.run`, after selecting the device and before authorization, calls `file_stager.stage(spec, device, context)` when a file lives elsewhere.
- `transfer/staging.py` `FileStager` runs a REAL `transfer.send` task for each such file through `TaskManager.run`: the user is asked first (the dialog shows the real path and devices), authorization and audit apply, and both devices apply their folder rules. It then waits for the transfer (cancelled after 30 min) and gives the task the path where the file arrived (`saved_as`). Declined, failed, cancelled or timed-out copies fail the task with a plain `reference_needs_transfer: ...` reason.
- The model never chooses a device or path. Server-side consumers (not a transfer device) still fail; that and `ArtifactStore` are Phase 3 part 2.
- Found while wiring: `app_context` constructs `TaskOrchestrator` without `orchestrator_config`, so `orchestration.*` in config.yaml was never applied. The reference flags are now applied from config in `app_context`; passing the whole config changes other defaults and is a separate change (TODO).

## 22. Implementation notes: Phase 3 (part 2)

- `transfer/artifacts.py` `ArtifactStore`: per-user, ids `art_<16 hex>` (never paths), owner checked on every read, 0600 files, TTL 1 h, 20 per user, leftovers deleted at start. `data/artifacts/`.
- A transfer to the SERVER (`to_device == "server"`, `TransferService.create`) is the relay's upload leg only: after the size and sha256 check the blob is MOVED into the store and the transfer is `done` with `saved_as = art_...`. No destination device, no second leg.
- Builtin `transfer.stage` (HIGH risk, asks the user, remembered approval pins `path` + `from_device`; `transfer.*` is never an agent tool or a reference target) starts that transfer. `FileStager` uses it when the task's target is the built-in sentinel `self`, so a server-side task gets the artifact id where the file path was.
- `artifact.inspect` (builtin; only registered when a store exists) returns name, size, media type, sha256 of an artifact. It is the first server-side consumer, and shows the whole chain: photo on the phone -> `transfer.stage` (approval) -> `artifact.inspect`.
- Image input to models is built (section 25). Server-produced files and server -> device copies are section 26.

## 23. Implementation notes: taint tracking

- `planning/taint.py`: `output_untrusted(capability)` is an allow-list of trusted outputs (own system data: `device.info`, `time.*`, `calc.eval`, `task.*`, `schedule.*`...); everything else is untrusted (the answer to open question 4: defaulting to untrusted, declared in code, not in manifests, so no plugin version bump).
- `DAGScheduler` keeps a per-run `tainted` set of spec ids. A task is added when it completes if its capability's output is untrusted OR it read a tainted value through a `$ref` (so taint passes through a trusted step such as `calc.eval`). Only values read through `$ref` are tainted; a literal parameter never is, and `depends_on` alone does not taint.
- A task that reads a tainted value gets `metadata["tainted_inputs"] = [param, ...]` (set by the scheduler only; the planner builds metadata itself) and its trace input records carry `untrusted: true`. Switch: `orchestration.task_reference_taint` (default on; has an effect only with `task_references`).
- `TaskManager.apply_authorization`: when an action would have run without a prompt only because a remembered grant or a server pre-approval (schedule consent, admin tester) answered for it, a tainted task becomes `APPROVAL_REQUIRED` with a reason naming the parameters; `_confirm_if_needed` ignores standing grants for it. An action that never asks for approval is not made to ask (the rule targets actions the user approves, not every consumer).
- `SecurityManager.confirmation_info`: a tainted task offers `ONCE` only, `can_bind_params` false, and `untrusted_inputs` lists the parameters. `grant_from_confirmation` validates against the same info, so a "remember" request is refused server-side.
- A scheduled run has nobody to approve: with a tainted input it waits like any unapproved action instead of running under the schedule's consent.
- Still open: apps showing `untrusted_inputs` in the dialog (the reason text already says it); trusting individual manifest-declared outputs; actions that never ask (e.g. `notifications.send`) still take tainted text.

## 24. Implementation notes: declared output shapes

- A capability may declare the shape of its result: manifest `capabilities[].outputSchema` (same JSON-Schema subset as a parameter: `type`, `properties`, `items`, `description`; mirrored in `manifest.schema.json` and `CapabilitySpec.outputSchema`) or `BuiltinCapability.output`. It reaches the planner as `output` in the capability entry (`PluginManifest.capability_schemas`, `CapabilityRouter.describe_capabilities_with_schema`, `BuiltinCapabilityRegistry.describe_with_schema`).
- `planning/output_shapes.py` (pure): `describe_shape` renders it as one line, shown to the planner as `result: {iso: string, ...}` under the capability; `output_reference_problem` checks a `$ref` path against it (the path must exist, an object with no declared properties accepts any key, and the field's type must fit the parameter's type; integer fits number).
- `GoalDecomposer._normalize_tasks` runs that check when it parses a reference, so a wrong path or type is a planner error (the plan is retried with the message) instead of `reference_unresolved` or `reference_type_mismatch` at run time. A producer that declares nothing is not checked, as before. Runtime checks are unchanged and still run.
- Prompt `planning.goal_decomposition` v1.2.2: "only reference a result whose shape you know" now points at the `result:` line.
- Declared so far: built-ins `calc.eval`, `time.now`, `time.convert`; plugins `device_info` (`device.info`), `location` (`location.get`), `files_server` (`files.list/read/write/stat`), `files` android (same four) and linux (text fields only), `browser` (`browser.navigate/fillForm/book`). Each is a new patch version (device_info 1.0.2, location 1.0.2, files_server 1.0.1, files 1.1.2, browser 1.0.5; released versions are immutable and CI compares with the PR's base branch). A device running an older version has no shape and is not checked.
- A shape lists EVERY field the plugin returns (read from its code), so a path that is not listed is rejected. The native Linux `files` plugin returns every value as text and its fields are not all known, so it declares `additionalProperties: true` and only the text fields.
- Found while reading the code: `files.read` returns the text as `content` on server/linux and as `text` on android. Each manifest declares what its own plugin returns; a plan that reads `/content` from an android read is now rejected while planning. Making them the same is a separate change.

## 25. Implementation notes: image input (vision)

- `LLMMessage.images` (`ImagePart`: PNG/JPEG/WebP/GIF bytes, 5 MiB, at most 4, user messages only). OpenAI-compatible providers send `content` as parts with a `data:` URL (`provider._oa_message`); Gemini sends an inline part per image; text-only requests are byte-for-byte what they were. Traces show a label, never the pixels.
- Builtin `image.describe` (`pai/vision/`, README there): `image` is a file parameter (in `FILE_PARAMETERS`, `x-pai-kind: file`), so a photo from `camera.capture`/`screen.capture` reaches it through `$ref`, and the existing staging (`transfer.stage`, artifact store) brings it to the server. It reads the type from the bytes, refuses a model with `vision: disabled`, calls route `vision` (`llm_routes.vision`, unset = default model), runs the answer through `PromptGuard.sanitize_response`, and returns `{text, media_type, size_bytes, model}` (declared output shape).
- It asks every time (the picture goes to the model provider) and its output is untrusted for taint tracking. A photo plan therefore has two prompts: the copy to the server and the send to the model.
- Not done: images from the chat input box, more than one image per call, vision for agents, a size reduction before sending.

## 26. Implementation notes: server-produced files and server -> device copies

- `artifact.create` (builtin, LOW risk, only registered when the `ArtifactStore` exists): writes a text file (up to 256 KiB, name cleaned to a bare file name) into the store as the caller's own artifact (`ArtifactStore.create`, same 1 h TTL, 20 per user, 0600). Its output is `{file: art_..., name, size_bytes, media_type, sha256}`. Output is untrusted by default (taint), so a consumer of its file is tainted like any other.
- `planning/artifacts.py` `SERVER_PRODUCERS` (`artifact.create` -> `/file`): `file_from_output` gives a handle on the pseudo device `self` whose path is the artifact id (only a real `art_<16 hex>` id is accepted, never a path). A server-side consumer (`artifact.inspect`, `image.describe`) needs no copy.
- A device consumer (`files.read|stat|copy|move`) is placed by the router; `FileStager` sees the file on `self` and runs a real `transfer.send` with `from_device: "server"`. `TransferService._create_from_server` checks that the caller owns the artifact, the destination device (owner, remote-use switch unless the request comes from that device, online, Files plugin), copies the blob into the relay (the artifact stays until it expires) and sends `transfer.download`. Only the download leg exists. The user is asked first, as for every `transfer.send`; the device applies its own folder rules and never overwrites.
- `transfer.*` is still never a reference target: delivery to a chosen place is `files.copy` with `source` = the file reference and a `destination` written in the plan.
- Tests: `.venv/bin/python -m pytest tests/transfer/test_server_produced_files.py -q`.

## 27. Proposal: fan-out and aggregation (`foreach`)

Status: step A BUILT (2026-12-15, section 33 says what was built and where it differs); steps B to D are still a PROPOSAL. Borrowed from `typed_dataflow_proposal.md` (section 5), cut down to fit what sections 4 to 26 already enforce.
Written against `planning/dag_scheduler.py`, `planning/references.py`, `planning/models.py` (`TaskSpec`). Checked against `tasks/manager.py` (`apply_authorization`, `_confirm_gate`, `manifest_execution`) and `_DagRun`; items still marked (verify) were not read.

### 27.1 Problem

A plan is static: the planner writes every task before any result exists. "Download each of the papers the search found, then summarise them all" has no
plan, because the number of downloads is not known when the plan is written. Today the answer is an agent (ReAct loop): slower, costlier and not verifiable up front.

### 27.2 Goals and non-goals

Goals
1. One task template can run once per item of an earlier task's list output, with a hard cap on the count and on concurrency.
2. A later task can read all the results as one list.
3. Every rule from sections 9, 18 and 23 still holds for each instance: authorization, confirmation from the manifest, `no-ref` sinks, taint, trace of inputs, folder rules.
4. The planner still never sees values.

Non-goals (v1)
- Conditionals, loops with state, nested fan-out (a `foreach` inside a `foreach`), planner-written code, custom aggregators, string templating.
- Unbounded fan-out. There is always a cap, checked before and during the run.
- Replacing agents: "decide what to do with each result" stays an agent job. This is for the same fixed action applied to every item.

### 27.3 Syntax

Same `{task, path}` shape as `$ref`, so the pointer rules, the implied dependency and the declared-shape check are reused. A task gets one optional key, `foreach`
(a `TaskSpec` field, or `metadata["foreach"]` first, to avoid a model change; verify):

```json
{
  "id": "dl", "capability": "browser.download",
  "foreach": {"task": "search", "path": "/results", "max_items": 20, "max_concurrency": 4},
  "parameters": {"url": {"$item": "/pdf_url"}}
}
```

- `foreach.task` / `path`: the producer and a JSON Pointer to a LIST in its output. The producer is added to `depends_on` like a `$ref` producer.
- `$item` (new, valid only inside a task that has `foreach`): `{"$item": "/pdf_url"}` is a whole parameter value, a JSON Pointer into the CURRENT item
  (`""` or omitted = the whole item). Like `$ref`: whole value only, no interpolation, no nesting. A task may mix `$item` with ordinary `$ref` and literals.
- `max_items`: the planner's own ceiling (optional). The effective cap is `min(max_items, security.authorization.foreach_max_items)`.
- Aggregation is a `$ref` with a registered `aggregate` keyword on a task that FOLLOWS the fan-out:

```json
{"id": "sum", "capability": "llm_reason", "depends_on": ["dl"],
 "parameters": {"context": {"$ref": {"task": "dl", "path": "/title", "aggregate": "collect"}}}}
```

Registered aggregators (a code table, not planner code): `collect` (list of each instance's value at `path`, in INPUT order, failed or skipped items kept as explicit
gaps, see 27.6) and `concatenate` (text values joined with a newline, only when every value is text). Anything else is `reference_invalid`.
A `$ref` to a fanned-out task WITHOUT `aggregate` is rejected at plan time: "which instance?" has no answer.

### 27.4 Runtime model

The scheduler's `task_map` is fixed at start today. Fan-out adds nodes while the run is going:

1. The task `dl` waits like any other until its dependencies (including `foreach.task`) are complete.
2. The scheduler reads `outputs[foreach.task]` at `path`. It must be a list; else `dl` fails `foreach_not_a_list`. Empty list: `dl` completes with no children and an empty aggregate (the fan-out itself is not a failure). A consumer that references that aggregate then fails `reference_unresolved` ("the value ... is empty"), because `resolve_parameters` rejects every empty value; this is the same behaviour as a `web.search` that returns nothing, and keeps "nothing found" visible instead of writing an empty file.
3. List longer than the cap: `dl` fails `foreach_too_many` (no silent truncation). Nothing is started.
4. For item `i` the scheduler creates a child spec id `dl#i` (`TaskSpec` copy; `$item` resolved into the parameters; `depends_on` of the parent minus the producer; `metadata.foreach = {parent: "dl", index: i}`).
   Children run through the SAME `run_one` / `_resolve_task_references` / `TaskManager.run` path, so a child is an ordinary task for authorization, confirmation, audit, retry and traces.
5. A semaphore per fan-out (`min(max_concurrency, security.authorization.foreach_max_concurrency)`) limits the children of ONE parent, nested inside the existing global `max_concurrency`.
6. The parent `dl` is a virtual node: it is `completed` when every child finished (any outcome), `failed` only under the `all_or_nothing` policy (27.6). `outputs["dl"]` is the ordered list of child outputs, which is what `aggregate` reads.
7. Idempotency key per child: `request_id:dl#i` plus the resolved-input hash (already planned in section 7), so a retry never re-fans-out and a changed item is not deduplicated away.

Checked in `dag_scheduler.py` (what adding nodes mid-run needs):
- `_DagRun.nodes` is a plain dict filled once by `init_nodes`; `mark_running` / `mark_done` silently do nothing for an unknown id. So the expansion step must add a `DagNodeSnapshot` for each child, or the child runs but never shows in the admin DAG view. `to_snapshot` and the edges (`d in self.nodes`) then work unchanged.
- The launch loop and `_propagate_skips` iterate `task_map`, and kill (`spec_id not in run.task_map`), `res.capability = task_map[tid].capability` and the `total=len(task_map)` in finish events read it. Easiest: add the children to `task_map` between loop passes (no `await` inside the iteration, so mutating it there is safe). `total` then grows mid-run: progress events must say so.
- The parent must NOT go through `run_one`: the launch loop treats every `task_map` entry as runnable. Needs a branch ("has `foreach` -> expand, do not launch") and a completion hook ("all children finished -> mark the parent done, store `outputs[parent]`"). The parent has no future, so kill/cancel of the parent = cancel its children.
- `_detect_cycle` runs once at the start, before expansion; children only depend on what the parent depended on, so they cannot create a cycle.
- Recovery of archived runs reads node snapshots (data), so children recover like any node.
Verdict: no redesign, but not a tiny change: about a scheduler branch for expansion plus one for parent completion, plus the node/`total` bookkeeping.
- `_runtime_ids` maps `dl#i` through the idempotency key prefix as it does for spec ids (verify).

### 27.5 Verification (`PlanVerifier` / `GoalDecomposer._normalize_tasks`)

Plan time, before anything runs:
- `foreach.task` exists, is not the consumer, adds no cycle; `path` valid against the producer's declared output shape and that field is an ARRAY (`output_reference_problem` extended); undeclared shape: warning `foreach_unchecked`, runtime check still applies.
- `$item` only in a task with `foreach`; item pointer valid against the declared `items` shape when known; parameter type compatible (same rules as section 5).
- `$item` and `$ref` obey `ref_denied`: the `no-ref` families (`shell.`, `input.`, `keyboard.`, `computer.`, `transfer.`, `agent.`, `chat.`, `schedule.`, `watch.`), `BOUND_PARAMETERS` and device-choosing parameters can never be fanned out or take an item. So `foreach` over `shell.exec` is impossible by construction.
- A `$ref` to a fanned-out task needs a registered `aggregate`; `aggregate` only on a fanned-out producer.
- No `foreach` inside a `foreach` child, no `foreach` on a task that is itself an aggregator input producer of another `foreach` in v1 (keep depth 1).
- At most `security.authorization.foreach_max_per_plan` (default 2) fan-out tasks per plan.
- A plan with `foreach` is rejected while `orchestration.task_foreach` is off (like `references_disabled`).

### 27.6 Failure policy

Default `partial` (the only v1 choice that fits "download all the papers"): a failed or skipped child leaves a gap, the parent still completes, and the aggregate for a `collect` is a list where each slot is the value or `{"_error": "<code>"}`; `concatenate` skips gaps. The consumer's trace records `items_ok / items_failed`. The final reply is told how many items failed (the results block already carries failures).
Optional `"on_error": "all_or_nothing"`: the first failed child cancels the not-yet-started siblings and fails the parent; dependants are skipped as usual.
A child that fails with a security outcome (denied, not approved) is NEVER retried or replaced; it is a gap.

### 27.7 Security (what changes the threat model)

Fan-out multiplies one action by N, so the checks that were per task must hold per instance and in total.

1. **Approvals do not multiply silently.** Checked in `tasks/manager.py`: confirmation is strictly per runtime task (`apply_authorization` marks the task, `_confirm_gate` pauses THAT task and publishes `task.awaiting_confirmation`). Children would therefore show N separate dialogs, and the two existing shortcuts do not help: a standing grant is skipped for a tainted task, and `context.pre_approved` is skipped too when the task is tainted (`if context.pre_approved and not tainted`), which is the normal case for fan-out over web data. Marking children pre-approved would also be a bypass of the rule that approval is the user's decision on the real values.
   Decision: step A refuses `foreach` on any capability that asks first (`requires_confirmation` is on the `TaskSpec`, filled from the manifest, so the verifier rejects it at plan time with `foreach_needs_confirmation`). Only reading/looking capabilities fan out in A. Step B adds the batch approval below.

   **Batch approval (step B).** It reuses the existing confirmation machinery; the only new gate logic is one branch in `TaskManager._confirm_gate`.
   1. *Expansion.* When the parent is ready the scheduler builds the N child specs with `$item` resolved. For each child it computes `h_i = sha256(capability + canonical JSON of the resolved parameters)`. The set `{h_i}` is exactly what the user will approve.
   2. *Gate task.* Before any child starts, the scheduler runs ONE real task through `TaskManager.run`: the new built-in `foreach.approve` (`requires_confirmation`, explicit entry in `security/risk/registry.py`, as `tests/security/test_builtin_safety_consistency.py` requires). Its parameters are the preview: capability, item count, first K item previews (`preview_parameters`), set hash. The scheduler sets `tainted_inputs` on it, so `SecurityManager.confirmation_info` already makes it `ONCE` only with no remembered approval. Because it is an ordinary task, the dialog, `POST /tasks/{id}/confirm|deny`, the push notification, the audit entry and the rule that voice never confirms all work unchanged; the app needs no change.
   3. *Answer.* Deny cancels the gate task: the parent fails `foreach_declined`, no child runs. Approve completes it; the scheduler then registers a `BatchApproval(gate_task_id, user_id, request_id, capability, remaining: Counter[h_i])` in `TaskManager` (server memory only) and starts the children.
   4. *Child gate.* Each child still runs `apply_authorization` and `_confirm_gate`. A new branch, placed BEFORE the "tainted: ignore standing grants" branch, lets a child skip its own dialog only when ALL hold: a `BatchApproval` is registered for `task.metadata["batch_gate"]`; its `user_id`, `request_id` and `capability` equal the child's; and the hash of the child's FINAL `task.parameters`, computed at that moment, is in `remaining` (each hash usable once, then decremented). The child writes an audit event ("approved by batch <gate id>") and a `task.confirm` span with `outcome: batch`, then returns. The code after the gate already calls `authorize_task(task, approved=task.requires_confirmation)` and mints the tokens, so that part does not change. Authorization DENY (it runs earlier), remote-access switches, the device's own re-check and folder rules still apply per child.
   5. *Anything else asks.* A child whose hash is not in the set (parameters differ, hash already used, registry lost) falls through to its own individual dialog, so it fails closed.

   Why it cannot be forged or widened: the approval lives only in server memory keyed by the gate task id; `metadata["batch_gate"]` is a pointer set by the scheduler, never authority (a value the planner writes is overwritten); it binds exact resolved parameters, not "anything this capability does"; it is once-only and never becomes a grant (`can_bind_params` false), so it cannot turn into a session/always/any-parameters approval; a restart loses the registry and children then ask one by one.

   Risk limit, a security setting the owner decides: `security.authorization.foreach_batch_max_risk` = `low` | `medium` | `high` (default `medium`; CRITICAL and hard-denied capabilities are never batched whatever the value). A capability whose risk (the same `max(manifest, registry, pipeline)` that `confirmation_info_for` computes) is above the setting is rejected in `foreach` at plan time (`foreach_risk_not_allowed`, the message names the setting), so nobody gets 20 separate dialogs by surprise. With `high` it uses the same once-only batch gate: still no remembered approval, no binding. `BOUND_PARAMETERS` and `no-ref` capabilities (`shell.`, `process.kill`, ...) are already excluded. A fan-out whose children need file staging (their own `transfer.send` dialogs, which the batch does not cover) is rejected at plan time. The approval covers capability + parameters, not the device: the router still picks each child's device and the per-device switches apply per child. The item cap keeps the dialog readable.

   Code touched: new built-in `foreach.approve` (+ risk registry entry); `TaskManager` (registry, `_confirm_gate` branch, audit); `DAGScheduler` (approved set, gate task, registration, `foreach_declined`); verifier (risk limit, staging rejection); config flag.
   Tests: one dialog approves exactly N children; decline runs nothing; a child whose parameters changed asks again; a hash cannot be used twice; a forged `batch_gate` in the plan is ignored; a tainted fan-out offers once only and no "remember"; another user's or another request's approval is refused; a restart makes children ask one by one; a HIGH-risk capability is rejected at plan time; voice-origin requests cannot confirm the gate task.
2. **Caps are security controls**, not tuning, so they are security settings (`security.authorization.foreach_max_items` default 20, `foreach_max_concurrency` default 4, `foreach_max_per_plan` default 2) and an overall task budget per request. Enforced in the verifier (declared `max_items`) AND at run time (actual list length). A hostile page cannot make the list longer than the cap.
3. **Taint.** Items come from `outputs[foreach.task]`: if that task is tainted, every child is tainted (`metadata.tainted_inputs` names the `$item` parameters) and the aggregate output is tainted. Taint through an aggregator follows the `$ref` rule already in `dag_scheduler.py`.
4. **No-ref sinks.** See 27.5. An item can never become a command, a device id, a transfer target or an input into another app.
5. **Remote access, folder rules, redaction.** Unchanged and per child: each child is authorised against its own device; devices re-check; trace masks apply to `$item` parameters exactly as for `$ref` (`hide_referenced`).
6. **Schedules and voice.** A scheduled action cannot hold `foreach` (no plan to read from, like `$ref`). Voice never confirms the batch dialog.
7. **Agents** do not get `foreach` (same as `$ref`).
8. **Cost and abuse.** Per-user usage limits (`UsageGuard`) apply per child call, so a fan-out of LLM tasks stops at the user's limit; the failing children are gaps with the limit code.

### 27.8 Observability and the causal graph

- Children are `dag.task:<capability>` spans with `foreach = {parent, index, of}` and the usual `inputs` records (param, from_task = the producer, path = the item pointer, kind, size, sha256, untrusted; never the value).
- The parent gets one `dag.foreach:<id>` span: `items`, `cap`, `concurrency`, `ok`, `failed`, `skipped`, `batch_confirmed`.
- `pai.causal`: each child is a node with `PRODUCED`/`CONSUMED` edges from the producer data node; the aggregate is a `data` node consumed by the next task. "3 of 20 items failed, so the summary is partial" becomes a verified anomaly instead of a silent shortfall.
- `/why` can say which item index failed and with which code.

### 27.9 Planner changes

New prompt version of `planning/goal_decomposition` (the current one was v1.3.1 when this was written, so v1.4.0; new file, `_meta.yaml` `versions` + `current`, update `tests/prompts`): explains `foreach`, `$item` and `aggregate`, shows the "search, download each, summarise all" example, states the cap, and repeats "only fan out over a list whose shape you know (`result:` line)". Shown only when `task_foreach` is on, like the file-reference guidance in v1.2.1.

### 27.10 Configuration

The feature flag is `orchestration.task_foreach` (default off, needs `task_references`), next to `task_references`. What a fan-out may do is a security decision for the owner and lives next to `input_grant_scope` in `security.authorization`: `foreach_max_items` (20), `foreach_max_concurrency` (4), `foreach_max_per_plan` (2), `foreach_batch_max_risk` (`medium`; section 27.7). The defaults are the recommended ones; raising the risk limit to `high` is the owner's explicit choice. Applied at startup (reloadable later, like the other security keys: verify). Every key must exist in the `Config` model (`pai-validate-config`); applied from config in `app_context` (see the note in section 21 about `orchestrator_config`).

### 27.11 Phases

| Step | Content |
|---|---|
| A | `foreach` + `$item` + `collect` for inline kinds, verifier rules (incl. `foreach_needs_confirmation`), caps, `partial` policy, traces, node/`total` bookkeeping in `_DagRun`; only capabilities that never ask first |
| B | Batch confirmation gate (new `TaskManager`/`SecurityManager` code, 27.7) so capabilities that ask first can fan out; taint through children and aggregate |
| C | `concatenate`, `all_or_nothing`, per-item file outputs (each child's file handle; staging per child) |
| D | Admin DAG view of children, causal graph nodes, `/why` item wording |

### 27.12 Worked example

Goal: "find 5 papers on diffusion models, summarise each, save one report".
`search` (`web.search`, json `{results:[{title,url}]}`) -> `sum` (`llm_reason`, `foreach` over `/results`, prompt literal, `context: {"$item": "/url"}`, output text) -> `report` (`files.write`, `content: {"$ref": {"task": "sum", "path": "/response", "aggregate": "concatenate"}}`).
`search` returns 5 results; `sum#0..4` run 4 at a time; one fails (timeout) so slot 3 is a gap; `report` writes 4 summaries. `files.write` asks first: the dialog shows the real content and path, once only, because the content is tainted (web-derived). The trace says `items_ok: 4, items_failed: 1`.

### 27.13 Alternatives considered

- **Planner emits N copies of the task**: needs N known at plan time; wastes planner tokens; cannot react to the real list length.
- **An agent per item**: heavy, unverifiable, and agents cannot use `$ref`.
- **Planner-written map expressions or JSONPath selectors** (`$[*].url`): more expressive but invites quoting and injection bugs; a single pointer plus a fixed `foreach` keeps the verifier able to prove the plan.

### 27.14 Test plan

- Verifier: `$item` outside `foreach`, non-array path, array shape mismatch, `foreach` on a `no-ref` capability, nested `foreach`, missing `aggregate`, too many fan-outs, flag off.
- Scheduler: expansion order, concurrency never above the cap, empty list, list over cap fails with nothing started, retry reuses resolved items and does not re-fan-out, partial gaps in order, `all_or_nothing` cancels siblings, idempotency key includes the item hash.
- Security: batch confirmation shows resolved items and is once-only, declining cancels all, tainted producer taints every child and the aggregate, hostile long list stops at the cap, `shell.exec` cannot be fanned out, usage limit stops later children, schedule with `foreach` rejected, voice cannot confirm.
- Observability: children spans carry `foreach`, trace has hashes only, causal graph edges.
- Prompt tests for v1.3.0.

### 27.15 Open questions

Settled by reading the code:
1. Batch confirmation: no existing mechanism fits (27.7 item 1). Step A avoids it; step B builds it.
2. Adding nodes to a running `_DagRun`: possible with two scheduler branches and node/`total` bookkeeping (27.4).
3. Timeouts: `TaskManager.run` already applies `manifest_execution` (the manifest's `timeoutSeconds` wins over whatever the spec says), and children are copies of the parent spec, so a child gets its capability's own timeout. Only a capability with NO declared timeout falls back to `TaskSpec.timeout` (10 s default), which is the existing behaviour for every task and not specific to fan-out; for built-ins (`llm_reason`) the decomposer sets it on the spec the children copy.

Settled by reading the frontend and the event code:
4. App display: the Flutter task stream ignores every `dag.*` frame (`frontend/lib/tasks/task_events.dart`: "Only `task.*` frames carry a task. `dag.*` ... are ignored here"). The app shows runtime `Task`s, one per `TaskManager.run`, so each child appears as its own task row with no change. There is no plan-level progress `i/N` in the app today; that would be a new `dag.*` consumer (a `dag.foreach` progress event the app has to learn to read). v1: N rows, which is why `foreach_max_items` (default 20) also protects the task list.
5. `total` growing: no client uses it as a fixed progress denominator. `dag.task_finished.total` is not displayed anywhere I found, and `dag.started.task_count` is only shown by the admin events log (`state.js`: "N nodes") and the trace highlight "Tasks planned" (`span_highlights.js`), both as a plain number. The admin DAG panel reads `_DagRun` snapshots, not these counters. So a growing `total` is safe. To keep "planned" honest, emit a new `dag.expanded` event (`parent`, `items`) and add its count to the trace's `dag.foreach` span rather than changing `task_count`.

Still open:
- Plan-level progress in the app (`dag.foreach` progress frames; optional, not needed for step A).
- The admin events summary (`summarizeEvent`) needs a line for `dag.expanded` (cosmetic).
- Per-item retry: `TaskSpec.retry_count` is 3 by default; for children, only retry when the capability's manifest says `retryable` (already enforced by `manifest_retryable`), never after a denied or declined outcome.

## 28. `*` projection in a reference path (implemented)

Status: implemented in `planning/references.py` (`resolve_pointer`, `parse_ref`) and `planning/output_shapes.py` (`resolve_shape`). Tests: `tests/planning/test_task_references.py`, `tests/planning/test_output_shapes.py`.

Problem: `/results/0/title` reads one element. "Give one task the title of every result" had no form, short of a fan-out (N tasks to project one field) or passing the whole list.

Rule: a `*` token on a LIST applies the rest of the pointer to every element and returns the list of what it found: `/results/*/url` on `{"results": [{"url": "a"}, {"url": "b"}]}` is `["a", "b"]`.
- At most ONE `*` per path (`reference_invalid` otherwise): no lists of lists, no cross-products.
- `*` only on a list. On a dict it is an ordinary key, so an output that really has a key named `*` still works; a dict without it is `reference_unresolved`.
- If ANY element lacks the rest of the path the whole reference fails `reference_unresolved`, naming the element index. Nothing is skipped or guessed.
- The result is a list, so every existing rule applies to it unchanged: it must be non-empty (an empty list is `reference_unresolved`), at most 64 KiB, and must fit the parameter's declared type (`array`; a `string` parameter is `reference_type_mismatch`); taint follows the producer as always.
- Plan time: `resolve_shape` follows `*` through `items` and reports the result as an array of the field's type, so `/results/*/url` into an `array` parameter is accepted, into a `string` parameter is rejected, and a field the declared `items` does not have is rejected. A producer that declares nothing is not checked, as before.
- Not in this version: `*` on objects, filters, slices, recursive descent. The planner prompt is not taught `*` yet (a new `goal_decomposition` version, with its tests, is a separate change); until then only hand-written or replayed plans use it.

## 29. Decision record: the proposed typed-dataflow design (`design_docs/01_orchestration/dag_planner/typed_dataflow_proposal.md`)

Date: 2026-12-11. The proposal ("PAI: Typed Dataflow and Artifact Management System", status Proposed) describes a Data Resolver, an Artifact Manager, typed contracts, output manifests, fan-out/fan-in, provenance and a 5-phase roadmap. Sections 4 to 28 of this document are what we already built for the same problem (`$ref`, taint, files, `foreach`, `*`). We compared the two and took only what fits. Short version: we keep our model (an LLM-written plan whose values flow by whole-value references, with the security rules of sections 9, 18 and 23) and borrow the parts that fill real gaps. Where we say "rejected" it is for THIS system and today; the reason is given so the question is not reopened without new facts.

| Proposal element | Decision | Reason | Where |
|---|---|---|---|
| Separate control and data dependencies (`input_bindings` block next to `depends_on`) | **Rejected** (the idea is already covered) | A task can already depend on another without reading it (`depends_on` only), and a `$ref` implies its edge. A second block says the same thing twice, makes the planner JSON larger, and has to be checked in the planner, verifier and scheduler a second time. | section 4, 18 |
| Mandatory typed input/output contracts (JSON Schema for every task) | **Adapted**: optional `outputSchema`, checked at plan time, widened gradually | Mandatory means every plugin must declare every output; released plugin versions are immutable (each needs a new version), and native plugins (Linux C++, string-only ABI) cannot state all their fields. Optional + plan-time check gives the benefit where shapes are known; undeclared stays checked at run time. | section 24; TODO item 9 |
| Output manifest (immutable, versioned record per execution) | **Adapted** (light) | We take the record (kind, size, sha256, attempt, producer; never the value) for traces, `/why` and provenance. We do not take the manifest-commit protocol: a result is published once, when the executor returns. | TODO item 6 |
| Task execution attempts with their own ids; a retry never overwrites an earlier result | **Accepted** | Real gap: one runtime task per spec id today. Needed for provenance and replay. Keeps "a retry reuses the resolved parameters". | TODO item 5 |
| Staged, transactional output publishing and the 12-state task machine | **Rejected for now** | A task publishes ONE result; files already travel through the checksummed, resumable transfer relay. There is no case today of a capability returning several artifacts that can half-fail. It would rewrite `TaskManager`'s lifecycle for no behaviour gain. Revisit if a capability returns multiple artifacts. | n/a |
| Fan-out / fan-in / aggregation (`foreach`, map, `max_concurrency`, collect/concatenate) | **Accepted** (adapted) | The biggest gap ("do X for each result" cannot be one verified plan). Adapted: fixed registered aggregators only, hard caps, batch approval, taint through children. Custom (planner-written) aggregators **rejected**: planner-generated code in the data path is the injection risk the whole design avoids. | section 27; TODO items 2 to 4 |
| JSONPath selectors (`$[*].pdf_url`, `$item.field`) | **Adapted**: JSON Pointer plus ONE `*` wildcard | Full JSONPath has filters, recursion and expressions: an expression language the verifier could not prove against a declared shape. One wildcard on a list covers "this field of every element" and stays checkable. Implemented. | section 28 |
| Registered transformations (a `Transform` binding source) | **Rejected for v1** | Our rule is no implicit conversion; the planner inserts an explicit step (`files.read`, `llm_reason`). A transform registry is a second way to do the same. Revisit only as small pure built-in helpers if a real gap shows. | section 5 |
| Conditional execution, optional dependencies | **Deferred** | Needs a new scheduler concept (`run_if`) and no current goal needs it. Failure already skips dependants. Revisit with fan-out experience. | TODO item 4 |
| Artifact Manager with pluggable backends (local, remote, S3, device), dedup, compression, caching, retention | **Mostly rejected**; one part accepted | We have an `ArtifactStore` (per user, owner-checked, TTL, sha256) and the transfer relay. S3, dedup and caching solve a scale problem we do not have. Accepted: spilling large values to the store (today a value over 64 KiB just fails). | TODO item 7 |
| Automatic cross-device artifact transfer when the resolver sees a file is not reachable | **Rejected as proposed** | Our rule: a transfer asks the user first (the file leaves a device), the dialog shows the real path and devices, and each device applies its own folder rules. We already stage automatically AFTER that approval (`FileStager`). | section 21, 22, 26 |
| Separate services (Data Resolver, Artifact Manager, Result Store, Output Collector) and the `core/` package tree | **Rejected** | `DAGScheduler._resolve_task_references` + `planning/references.py`, `ArtifactStore`/`FileStager` and the task store already do these jobs; a parallel tree would duplicate them and need a migration with no behaviour change. | n/a |
| 11 new tables | **Rejected wholesale**; three small pieces accepted | Only the attempt id, the stored output record and a provenance table, in the existing database layer and migrations. | TODO items 5, 6, 8 |
| Provenance (every input traced to its source execution and artifact) | **Accepted** | Our traces carry `inputs` records and `pai.causal` has `PRODUCED`/`CONSUMED` edges, but nothing is queryable. Hashes only, never values. | TODO item 8 |
| Events carry ids, not payloads; the event bus is not the result store | **Already our practice** (accepted as a rule) | Traces hold descriptors and hashes; the new `dag.expanded` event follows it. | section 10, 27.8 |
| Idempotency keys for external side effects | **Already present**; extended | `request_id:spec_id` exists; we add the resolved-input hash and the attempt number. | section 7; TODO items 2, 5 |
| `stream_reference` type | **Not adopted** | No capability streams into another task; add when one does. | n/a |
| Security section (authenticate devices, short-lived credentials, SSRF, path traversal, quotas, artifact id is not a credential) | **Agreed; mostly already done** | Device tokens, SSRF guards, folder rules and owner-checked artifact ids exist. The proposal has NO taint tracking, approval binding, remembered-approval limits, schedule/voice rules or per-device remote switches; ours stay the primary model and every new feature must keep them. | section 9, 23 |
| Phased roadmap and test strategy | **Used as a model** | Our phases follow the same order (data flow, artifacts, multi-device, fan-out, reliability). | section 13, 27.11 |

What we did NOT take, in one line each, so it is not reopened: `input_bindings`, mandatory contracts, staged publishing and the 12-state machine, custom aggregators, full JSONPath, transform registry, S3 and other backends, automatic unprompted transfers, the `core/` service tree, the 11-table schema.

What is still to do from it (details in `TODO.md`, "Task data flow"): fan-out steps A to C, per-attempt ids, a stored output record, spilling large values, queryable provenance, wider declared output shapes, and later conditional edges. Configuration decisions are the owner's: the fan-out limits and the risk level that may be batched are security settings (section 27.10); the defaults are the recommended ones.

## 30. Implementation notes: device envelope in file handles (trace 194f5523)

- **Bug.** `pai-device` wraps every plugin result as `{"ok": true, "data": {...}}` (Android answers without the envelope). `planning/artifacts.py` `file_from_output` and `listing_entry_handle` read `path` / `entries` at the top level, found nothing on an enveloped `files.list` output, and a `files.grep` `path` `$ref` to `/entries/N` was refused with `reference_not_allowed`; the request failed.
- **Fix.** Both functions unwrap the envelope first (`_unwrap`, built on `_device_data` from `references.py`). Un-enveloped output is unchanged. Tests: `tests/planning/test_task_references_files.py::test_handles_are_found_inside_the_device_envelope` and `::test_files_grep_takes_each_entry_of_an_enveloped_files_list` (both fail without the fix).
- **User message.** `tasks/user_errors.py` maps `reference_*` and `references_disabled` errors to the code `plan_reference_error`: "an internal problem, not your fault" (`tests/tasks/test_user_errors.py`).
- **Where the error is traceable.** The failing span now has `error_origin` / `code_refs` ([tracing_architecture.md](../../07_observability/tracing_architecture.md)).

## 31. Implementation notes: a whole listing as a file parameter (trace 6faad075)

- **Mistake.** The planner passed `{"$ref": {"task": "task_1", "path": "/entries"}}` as `paths` of `files.read_many`. A listing gives ONE file at a time (`/entries/N`, section 6); the whole list, `/entries/*` and `/details` are refused for file parameters. The rule was right; the message was the generic "takes a file from an earlier task ... not text", which omits what works. The prompt already forbids it and gives the exact goal as the `files.grep` example, so the model ignored the prompt (the `files.read_many` manifest description said nothing about written paths).
- **Message.** `artifacts.file_reference_problem` now answers a `files.list` reference that is not `/entries/N`, to a file or path-like parameter, with `LISTING_AS_FILES` text: one entry at a time, or ONE `files.grep` with `glob`, `sort`, `max_files`, otherwise written paths.
- **Retry.** `Planner.create_plan` treats it like the "path from text" case: ONE replan whose feedback is that message (not the "use agent.start or ask" text), then the user is asked (`chat.ask`, `asked: file_choice`), so there are never three identical slow rejections (trace fdd8b216).
- **Plugin.** `files_server` 1.1.4: the `files.read_many` description and its `paths` description say the paths are written in the plan and not taken from a `files.list`. 1.1.3 is unchanged (released versions are immutable).
- Not done: accepting `/entries/*` for array file parameters (would let `read_many` take a listing's files; needs a security decision).
- Tests: `tests/planning/test_task_references_files.py` (hint, one entry still accepted), `tests/planning/test_plan_coverage.py` (one targeted retry, then ask).


## 32. Implementation notes: `/entries/*` for a parameter that takes a list of files

Decision (owner, 2026-12-11): accept `/entries/*` of a `files.list` for a parameter that takes a LIST of files. Today that is `files.read_many` `paths` only (`artifacts.ARRAY_FILE_PARAMETERS`).
- **Plan time**: `file_reference_problem` accepts exactly `/entries/*` from `files.list` for such a parameter; every other reference (`/entries`, `/details`, `/entries/*/x`, or `/entries/*` for a one-file or text parameter) is refused as before, with the targeted message (section 31).
- **Run time** (`dag_scheduler._resolve_task_references`): `listing_entry_handles` turns EVERY entry into a handle with the same per-entry rules as `/entries/N` (a relative name never leaves the listed folder; absolute names are kept; the device re-checks its folder rules on each path). All or nothing: an empty listing, more than `MAX_LISTED_FILES` (64), or one unusable entry is `reference_unresolved`; there is never a partial list.
- **Device**: the resolved list is on the device that listed it and is never copied: a task pinned to another device is `reference_needs_transfer`, and `FileStager.stage` refuses a list whose device differs from the target (`FILE_LIST_REFS_KEY`, `file_list_refs`). Trace input records show `kind: file_list` and a count, never the paths.
- **Taint and consent**: unchanged. The listing output is untrusted like any file result, so the consumer is marked tainted and asks once; `files.read_many` also asks (manifest `requireConfirmation`).
- **Prompt and plugin**: `planning.goal_decomposition` v1.3.2 teaches the form; `files_server` 1.1.5 says `paths` may be all entries of a `files.list`.
- Tests: `tests/planning/test_task_references_files.py` (plan-time acceptance and refusals, a run through the scheduler, empty/unusable listings, a task pinned elsewhere, the stager), `tests/prompts/test_goal_decomposition_task_references.py`.
- Still not done: `*` for other list parameters (none exist yet), copying a listed set between devices.

## 33. Implementation notes: `foreach` step A (PAI-ORCH-034 phase 2, 2026-12-15)

What section 27 step A became (summary and live results: `data_dependent_plans.md` section 7.5):
- `TaskSpec.foreach` (a `ForeachSpec` model: `task`, `path`, optional `max_items` / `max_concurrency`, extra keys refused), `{"$item": "/pointer"}` (`references.find_items`), `{"$ref": {..., "aggregate": "collect"}}` (`references.Aggregator`, the only registered aggregator). `planning/foreach.py` holds the phase A rules.
- Differs from 27.4: an item is NOT copied into the child's parameters. Each `$item` becomes an ordinary `$ref` to the list's producer at the item's own pointer (`/items/3/name`), so every reference rule holds per child without new code: `ref_denied`, the file-handle rule (a selected listing name is a file on the listing device only for a file parameter, checked against the listing's own names), the declared-type check, 64 KiB, and taint (an untrusted list taints every child, and the fan-out's result, so the aggregate's consumers).
- Runtime (`DAGScheduler.execute`, `run_fanout`): the parent is not launched as a task; children `id#i` run through `run_one` with a per-fan-out semaphore inside the run's own one; child nodes are added to the live view under the parent; `cancel` accepts a child id; cancelling the parent cancels every child. The parent's output is `ForeachResult` (`count`, `ok`, `failed`, `results[{index, ok, item, output | error, failure_class}]`), what the reply sees and what `collect` reads (a failed item is `{"_error": <class>}` in its place). The parent fails only when EVERY item failed (`foreach_all_failed`; 27.6 had it complete), or when it is refused before any item starts: `foreach_disabled`, `foreach_not_allowed`, `foreach_not_a_list`, `foreach_too_many` (no truncation).
- Eligibility (27.7 item 1, made concrete): the staged-planning probe allow-list (`stage_first.PROBE_CAPABILITY_IDS`), below HIGH static risk, not `BOUND_PARAMETERS`, not a no-ref family, no manifest confirmation; checked by the planner (with the manifest), the verifier and the scheduler. A child that would still ask at run time fails closed in `TaskManager._confirm_gate` (`foreach_needs_confirmation`), before pre-approval or grants are looked at.
- Caps: `security.authorization.foreach_max_items` (20), `foreach_max_concurrency` (4), `foreach_max_per_plan` (2); a plan's own `max_items` / `max_concurrency` can only lower them (`min`, not a refusal). No `foreach_batch_max_risk` (step B).
- Not built from 27: `concatenate`, `all_or_nothing`, per-item files, batch approval, a `dag.expanded` event, the causal-graph and `/why` views; a `collect` of an earlier STAGE's fan-out (only steps of the same plan). Tests: `tests/planning/test_foreach.py`, `tests/prompts/test_goal_decomposition_foreach.py`.

## 34. Implementation notes: an index into an empty list (ISS-0420, 2026-12-23)

- Seen in production (trace `idem_a8e865b2...`): "summarize the document" planned `document.list` then
  `document.summarize(doc_id = {"$ref": {"task": "task_1", "path": "/documents/0/id"}})`; the account had no uploads, so
  the pointer stopped at `0` and the user was told "an internal planning problem, not something you did wrong".
- `resolve_pointer` now raises a separate code, `reference_empty` (`references.EMPTY_LIST_CODE`), when a numeric token
  meets an EMPTY list, naming where the list was (`'/documents'`). An index past the end of a list that has items stays
  `reference_unresolved` (the planner's mistake). `tasks/user_errors.py` explains it as `source_empty` ("An earlier step
  found nothing ..., check that what you asked about exists for this account") and the causal rule
  `rule_reference_error` adds a hint. The failure class is unchanged (no replan: retrying finds nothing either).
- Tests: `tests/planning/test_task_references.py::test_an_index_into_an_empty_list_is_its_own_code_naming_where`,
  `tests/tasks/test_user_errors.py::test_an_empty_list_from_an_earlier_step_is_said_plainly_not_as_a_planning_fault`.

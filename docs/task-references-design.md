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

- **Flag:** `orchestrator.task_references` (default off), not `planning.task_references.enabled`, next to the other orchestrator flags. Off: the planner rejects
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

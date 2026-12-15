# TODO: suggestions and improvements

Not started. Items are grouped by area; nothing here is a known regression.

## Capability retrieval (planner)
- [ ] Turn on `orchestration.capability_retrieval` and compare traces (`retrieval`, `retrieval_shown`, `retrieval_of`, `retrieval_missed` on the planner span). Raise `capability_retrieval_families` if re-plans are frequent.
- [x] Follow-ups keep the previous plan's capabilities: the decomposer remembers them per session (bounded, in memory; `context["last_capabilities"]` overrides). Lost on restart.
- [ ] Embedding-based ranker (reuse the existing embedding model) if word matching falls back to the full list too often. Index capability id + description + parameter names per user; re-index on plugin install/remove/enable.
- [ ] Re-run `scripts/replay_capability_select.py` on new traces periodically; only 59 of 160 recorded plans were actually shortened.
- [ ] Send full parameter schemas only for the chosen capabilities and a one-line "also available" list for the rest.

## Document search (RAG)
- [ ] PDF text extraction on Android (docx and text only today). Needs a Dart or native library (e.g. pdfbox-android via the plugin channel) and a test on a real phone; skip encrypted and scanned PDFs with a reason. Remove `kPdfSupportNote` afterwards.
- [x] Files longer than 400 chunks are indexed in parts: `POST /documents/index` files take `start` (0 = replace, N = append from chunk N, up to 2000 per file); `pai-device` sends them that way and records a file only after its last part.
- [ ] Try real PDF extraction on Linux (`pypdf` is not installed in this environment, so it is untested).
- [ ] Check real search relevance with the embedding model on real documents.

## App: first run
- [ ] **First-run server setup** ([PAI-FE-010](design_docs/13_frontend/first_run_server_setup.md)). A fresh install points at `127.0.0.1:8000` (Android: `10.0.2.2`, emulator only), so a new user on a real phone cannot sign in and is not told why. Ask for the server first (reuse `ServerSection`, add a first-run gate and a "use the default" button for developers), check that it is a PAI server (`/api/v1/system/health`), and show "Cannot reach <url>" with a Change server button when sign-in fails on the network.
  - [ ] S1 `AppConfig.setupDone` / `markSetupDone`  - [ ] S2 "is this PAI" check in the connection test  - [ ] S3 `ServerSetupScreen` and the gate  - [ ] S4 typed unreachable error on the login screen  - [ ] S5 design record status, and fix the stale `.env` paragraph in `docs/getting_started/local-development.md` (line 89)
  - [ ] Later: QR code or `pai://connect?server=<url>` link from the admin panel and web chat page (needs an Android intent filter, a Linux handler, a scanner).

## Plugin settings and devices
- [ ] **File path resolution** ([PAI-PLG-015](design_docs/02_plugin_system/file_path_resolution.md), ISS-0292). "Downloads", "Documents", "root" reach `files.*` unresolved and are resolved against the backend's cwd, so they are always denied. Steps: resolver + scope fix (no device needed), device `known_folders` report (Linux, then Android), planner folder block + prompt version, clear `not_allowed` message, same resolver in transfer/watch/channels/documents.
  - [ ] **Other platforms (future work, after Linux and Android).** Windows: drive letters, `\` separators, case-insensitive compare, known folders through the Windows API (`FOLDERID_Downloads`), a platform-aware path type so it is not a rewrite. macOS: mostly the Linux logic (`~/Downloads`, `~/Documents`), but a sandboxed app needs user-granted access. iOS: a different model, not "alias to absolute path": the app has no browsable file system, so the user GRANTS a folder (document picker, security-scoped bookmark) and the resolver maps "Downloads" or a saved place to that grant, or returns `needs_permission` and asks the user to choose a folder. Today there is no Files plugin for these three platforms, so nothing is resolved there yet.
- [ ] On reconnect the device applies the backend's saved settings even if a live `plugin.config` frame was refused; decide whether that is right.
- [x] Linux device: a corrupt local settings file is set aside as `<plugin>.json.corrupt`, reported at ERROR level (once), and replaced by the server's settings after connecting; if the server is unreachable the device says the plugin runs on defaults. Open: the app does not show it (the device has no channel for a notice yet).
- [ ] Android 10 and older: shared-folder writes depend on the existing storage permission; verify on an old device.
- [ ] Confirm the Linux native files plugin really reads `PAI_FILES_ROOTS` (the `;` separator is confirmed, the reading was assumed).

## Scheduling
- [x] The planner can create duplicate schedules for one request (seen with two "Call mom" schedules). Done in `schedule.create`: an identical enabled schedule (same title, body, capability, parameters, device and time; one-shots within 60 s) is returned with `duplicate: true` instead of a second one.



## Native ABI v2: verification still missing (PAI-PLG-016)

Code and desktop tests are done and merged; these parts have never run (no Android SDK/NDK build of the app, no camera on the dev host).

- [ ] **Android parts of ABI v2.** Build and run the Android JNI loader, the Kotlin side and `NativeResultsTest.kt`: Gradle + NDK build of the app, then on a real device or emulator load a v2 plugin and check typed results and blobs (blob folder `cacheDir/blobs`, size/age limits). Only a desktop JVM harness with a stub `android/log.h` has been run.
- [ ] **`flutter test` for the new Dart `abiVersion` field** (`PluginInfo`, manifest `platforms.<p>.abiVersion`, `kManifestSchemaMax` = 3). A Flutter SDK is installed at `/data2/chethan/tools/sdk/flutter` (3.50.3); the CI frontend job runs it, but run it locally once and read the result.
- [ ] **`camera.stream` against a real camera.** Only the refusals, the no-device failure and the result shape are tested (no `/dev/video*` on the dev host). Check 1 to 4 JPEG frames come back as blobs, that it asks first, and that `interval_ms` and `duration_ms` limits hold.
- [ ] Same for `computer_control` on a real desktop (only the mock portal was used) and the rebuilt desktop library (`notifications.*`, `audio.*`) on a real session.

## Plugin capabilities: what is still missing

Done: `files_server` 1.1.2 and `files` 1.2.1 (Linux native) have `files.list` sort and filters, `files.read` tail/head/offset/length, `files.stat` extras, `files.grep|mkdir|hash|diff|du|archive|extract`; `system_server`, `git_server`, `docker_server` exist (see CLAUDE.md).

- [ ] **Android Files plugin** (`plugin_registry/plugins/files/1.1.2/android`, Kotlin; needs a new `files@1.3.0` android manifest and a gradle build on a machine that has the Android SDK). It still lists by name only and has none of the new capabilities. Port, in this order: `files.read` tail/head/offset/length, `files.list` sort/order/pattern/type/min_size/max_size/modified_after/modified_before + the 4th `modified` column, `files.grep`, `files.stat` extras, `files.mkdir`, `files.du`, `files.hash` (sha256), `files.diff`, `files.archive`/`files.extract` (zip and tar.gz with the same unsafe-member rules as `files_server`: no `..`, no absolute names, no links, never overwrite, size and count caps). Keep every path inside the existing `FileJail`/`SharedStorage` rules, and add Kotlin tests next to `FileOpsTest.kt`.
- [ ] Linux native `files` 1.2.1: `files.read_many` (the string-only plugin ABI cannot pass a list; needs a JSON-encoded `paths` string or an ABI change), `files.hash` sha1/md5, zip in `files.archive`/`files.extract` (tar.gz only, through the `tar` program), regex `files.grep` uses `std::regex` (ECMAScript, slow on pathological patterns; lines are cut at 2000 characters and the search stops after 15 s).
- [ ] Add the new capabilities to the frontend where they are listed by name (permission/consent dialogs, if any hard-code `files.*`).
- [ ] Server-side `files.search` was renamed `document.search`; the planner prompt (`prompts/planning/goal_decomposition` v1.2.6) still names `files.search` in one sentence. Fix it with the next prompt version.
- [ ] Other plugins from the gap table, not started: `desktop` (`clipboard.history`, `window.list|focus`, `power.lock|sleep`, `display.brightness`, wifi status), `phone` (`sms.*`, `call.dial`, `battery.status`, `alarm.set`, `timer.set`, `do_not_disturb.set`, `share.send`), `contacts` create/update/delete, `camera` (`camera.list`, settings, `camera.scan_qr`), `screen` (`screen.record`, `screen.ocr`, `screen.list_displays`), `input` (`mouse.drag`, `keyboard.shortcut`), `computer_control` (`computer.wait_for`, `computer.read_text`), `browser` (`browser.extract|click|screenshot|download|tabs`), notes (`notes.attach_file|pin`), documents (`document.convert|merge|diff|redact`), web search (`web.read_page|download`), and new plugins `calendar.*`, `email.*`, `package.*`, `db.*` (read-only queries).
- [ ] `docker_server` needs a server device that can run `docker`; the managed `pai-srv-*` container has no Docker socket on purpose (only `pai-provisioner` holds it).

## Auto-update after a code fix (deferred: "step 4")
Goal: push a fix to git and have the server and every device pick it up without logging in to each one.
- [ ] **Server (Python):** a signed webhook on push (or a systemd timer) runs `git pull`, `uv sync`, restarts, then a health check, and rolls back to the previous version if the new one does not start. Only a pinned branch or tag, never "whatever is on main".
- [ ] **`pai-device` (Linux / server):** `pai-device self-update` checks a release channel (git tag or release), verifies a signature or hash, installs into a separate environment, restarts, and rolls back if it crashes on startup. Crash-loop detection so a broken version is not retried forever.
- [ ] **Linux Flutter app:** an updater (AppImage or similar). **Android app:** cannot update silently (Play Store or a prompted sideload); show "update available" and open the install.
- [x] **Crash reports:** `pai-device` saves a redacted traceback when it dies and uploads it after the next start (`POST /devices/{id}/crash-report`); the owner reads it at `GET /devices/{id}/crash-reports`. Open: a screen for it in the app and the admin panel, and crashes of the Flutter apps (only `pai-device` reports).
- [ ] Broadcast `update.available` to connected devices when a release is published; each applies it on its own schedule (not while a transfer, watch or agent is mid-run).
- [ ] Extend the existing plugin release pipeline (`pai-check-plugin-versions`, `release-plugin` workflow, `pai-sync-versions`) to cover the runtime, not only plugins.

## Agents, watchers, transfers (built; follow-ups)
- [x] Agents: finished runs older than 30 days (`RuntimeLimits.saved_retention_days`) are deleted from the `agent_runs` table at start and about once an hour while spawning; running and paused ones never.
- [x] Agents: a call cut off by a restart is not run again; the resumed model is told it was interrupted and its outcome is unknown, and decides after checking.
- [ ] Reopen prompt and floating button: try on a real phone (overlay layout, drag, the accessibility-service gesture block, "Open PAI" fallback when the app is swiped away).
- [ ] Floating button: Talk opens the app on the voice screen because Android only gives the microphone to a foreground app. Revisit with a foreground service.
- [ ] Watchers: only `pai-device` runs them. Add Android / Linux-Flutter support, an app screen (`GET /watches` exists), and decide whether `watch.create` should ask for approval. Old finished watches are deleted after `watch.finished_retention_days` (30).
- [ ] Transfers: add a "send a file" button with a file picker in the app (today you ask PAI in chat). Folders (zip first), files over 1 GiB, transfer state is in memory (a server restart cancels what was in flight), relay copy not encrypted at rest.
- [ ] Transfers on the phone: re-login when the sign-in token expires mid-transfer, free-space check before receiving, confirm the Linux Flutter app's Files plugin id is `files`.
- [x] Push when an agent asks a question, finishes or fails (watches already pushed). Open: the app should open the agent screen when the push (`data.type == "agent"`, `agent_id`) is tapped; not checked on a phone.

## Causal execution graph (`pai.causal`): Steps 3 to 6
Done: Step 1 (graph builder, #77), Step 2 routing-decision record (#78) and state snapshot (#79). Data lineage waits for
task references (see the last block). Design of the whole idea: `src/pai/causal/README.md`.

### Step 3: root-cause analyzer (deterministic, no LLM)
- [x] `pai/causal/analyzer.py`: `diagnose(graph, failure_id=None) -> Diagnosis` (`root_cause`, `confidence`, `evidence[]`, `alternatives[]`, `unknown` when nothing is established). No failure given = the failures nearest the root.
- [x] Walk the failure's ancestors over `TRIGGERED` / `DEPENDS_ON` / `PRODUCED` edges, collect each ancestor's evidence, rank candidates by the earliest abnormal ancestor that has a verified path to the failure. Time order alone never makes a cause (edge `evidence` levels already exist).
- [x] Anomaly rules, one small testable function each: router `rejected` reasons (permission not allowed, not installed, incompatible), `candidate_count` 0, device offline or remote-use switch off in the `state.snapshot`, upstream task that completed in a few ms (nothing really ran, see `docs/api_reference/test.md` section 8), timeout, retry exhaustion, skipped-because-dependency, prompt/model version differs from the last good run.
- [x] Map each cause to a plain message and a hint (copied from `plugins.operations` wording, not imported, so the package stays stdlib-only; reuse the error codes and hints the plugin-operation and capability-diagnosis code already has; do not invent a second vocabulary).
- [x] Emit `FAILED_BECAUSE` edges with evidence `hypothesis`; only a verified reproduction (Step 5) may upgrade them to `verified_causal`.
- [x] Confidence rules written down and tested (single verified path = high, several competing abnormal ancestors = medium, only temporal = low, none = unknown). Never report a cause the evidence does not contain.
- [ ] (open: the analyzer tests build traces in the runtime's shape, no real traces were available) Fixtures from real traces (a permission-blocked device, an offline device, a plugin error, a timeout, a skipped dependent) kept under `tests/causal/fixtures/` after redaction.
- [x] Compare two traces ("what changed between the last success and this failure?"): diff of state snapshots, prompt versions, routing candidates, task results.
- [x] Cross-request patterns: same cause on the same device/capability N times, most frequent failing component, failure rate per device and per plugin version (read-only, from stored traces).

### Step 4: surface it
- [x] `GET /observability/{trace_id}/graph` (nodes, edges, evidence) and `GET /observability/{trace_id}/diagnose`, admin-only like the rest of `/observability`; response size bounded, values already redacted.
- [x] (button + diagnosis panel done; an interactive graph view and the Flutter screen for one's own failed requests are open) Admin trace viewer: graph view (failure highlighted, ancestors expandable, edge evidence shown) and a "Why did this fail?" button.
- [x] (slash command done; app screen open) Owner-facing: a `/why` slash command and an app screen for one's own failed requests. Enforce ownership exactly like tasks and traces do (someone else's request = "not found"); never show another user's devices or values.
- [ ] Optional LLM explainer on the existing fast route: input is the `Diagnosis` evidence only, output is plain wording; it may not add causes. Route it through `PromptGuard`, a new versioned prompt (`prompts/causal/explain`, see Prompt Versioning), counted in the user's LLM usage and limits.
- [x] Retention: graphs are built on demand from stored traces (`data/traces`); decide whether to cache them and how long (follow `admin.history_retention_days`).
- [x] Docs: README for `pai.causal` updated per step; add a recipe to `docs/api_reference/test.md` section 8.

### Step 5: replay and counterfactuals
- [ ] (routing replay done in `pai.causal.replay`; planner replay open) Deterministic replay of side-effect-free parts only: planning and routing with the recorded goal, context, prompt version and state snapshot. Report where the replay differs from the recorded run.
- [x] Counterfactual probes on the router ("would this have been routed if the permission were granted / the device online?") by re-running `resolve` against a modified copy of the recorded state. Result upgrades an edge to `verified_causal` only when the outcome flips.
- [x] Never replay or simulate-by-running anything with side effects (`shell.exec`, `files.write`, transfers, input control, schedules). Those stay described, not executed.
- [ ] (offline devices now recorded in the router decision; the rest open) Record enough at run time to make replay possible: LLM request/response refs for the planner call, the capability catalog shown to the planner, resolved model and route. Spill large payloads to blobs (existing `put_blob`), keep redaction rules.
- [x] Safety: replay is admin-only first, runs with a read-only context and no user credentials, and never writes memory (`MemoryGuard` path untouched).

### Step 6: proposed fixes
- [x] From a verified cause, propose a corrective action (turn on a remote-use switch, reinstall or enable a plugin, pick another device) as text for the user. No automatic action.
- [x] (no action is offered: proposals are text for the user, with the switch/approval they need named) If an action is offered, it goes through the normal approval path (`requires_confirmation` from the manifest, never scripted around), is audited, and respects every per-device switch.
- [x] (shown and recurrence tracked, in memory; acceptance is not reported by any screen yet) Track which proposals were accepted and whether the failure stopped recurring (feeds the cross-request patterns above).

### Cross-cutting
- [ ] Privacy review: traces hold user data. Check that `state.snapshot`, `decision` and future `inputs` never carry secrets, and that exports and the viewer apply the same redaction (`observability/redact.py`, `sensitive.py`).
- [x] (first pass) Privacy review of what traces hide: `observability/redact.py` now matches secret keys by suffix and case (`db_password`, `X-Api-Key`, `Set-Cookie`), hides a nested object under one, never hides plain numbers/booleans, and redacts enrollment secrets, GitHub/Slack/AWS keys, private-key blocks and `password=...` in free text. `state.snapshot` copies only named fields (tested). The router `decision` record is tested to hold only ids, ranks and reasons, and the "view complete" blobs are redacted when stored (export and viewer read them). Still open: future `inputs` need the same test.
- [ ] Hot-path cost: measure the `state.snapshot` span and the `decision` record on the fast chat path; skip them for CHAT turns if they show up in latency.
- [x] `state.snapshot` now also lists each device's installed plugins (version, enabled, permissions) and the trace comparison reports their changes; it skips them for a plain chat turn (no capability runs), which also answers part of the hot-path item below.
- [x] Add a per-step version/changelog note in `src/pai/causal/README.md` and keep `tests/causal` in the always-runnable test notes in `CLAUDE.md`.

### Task references (separate feature, design: `design_docs/01_orchestration/dag_planner/task_references_design.md`)
- [x] Phase 0: classify task outputs (text, json, number, boolean, list, file, binary, none) and write output descriptors (kind, size, sha256, media type; never the value) to the trace as `output_descriptor`. No behaviour change. (`pai.tasks.values`)
- [x] Phase 0 follow-up: declared result shapes are the manifest `outputSchema` (design section 24); a file result is recognised by `planning/artifacts.py` (`camera.capture|record`, `screen.capture`), not by a `_pai_file` field.
- [x] Phase 1: `$ref` between tasks for text/json/number/boolean/list, planner + verifier checks, runtime resolution, confirmation on resolved values, no-ref targets, `inputs` on `dag.task` spans, prompt v1.2.0. Behind `orchestrator.task_references` (off by default). Details: section 18 of the design doc.
- [x] Taint tracking (`planning/taint.py`, design section 23): values from untrusted content force a once-only approval. Follow-ups: apps show `untrusted_inputs` in the dialog; decide what to do with tainted text sent to actions that never ask (`notifications.send`).
- [x] Declared output shapes: manifest `outputSchema` / built-in `output`, shown as `result:` and checked while planning (design section 24); declared for `calc.eval`, `time.now`, `time.convert`.
- [x] `outputSchema` declared for device_info, location, files_server, files (android + linux text fields), browser (design section 24).
- [x] Second batch of result shapes (camera, contacts, phone, desktop clipboard/notifications, shell, screen; device.list, plugin.list, capability.list, account.activity, usage.get, memory.search).
- [x] Result shapes for the built-in `task.*`, `schedule.*`, `agent.*` and `watch.*` capabilities. Still undeclared: `input.*` (nothing reads its results).
- [ ] Still undeclared: computer_control, input, the other desktop capabilities, task.*, schedule.*, request.diagnose, agent.*, watch.*, transfer.*. Make android `files.read` return `content` like the other Files plugins (it returns `text`; needs an Android build to test).
- [ ] Phase 1 follow-ups: turn the flag on and compare real traces; manifest keyword `x-pai-no-ref` in place of the code list; mask referenced values in the admin task view only if an owner asks (today the owner sees their own task parameters).
- [x] Phase 2 (part 1): file handles (`planning/artifacts.py`) for `camera.capture|record`, `screen.capture`; same-device file references into `files.read|stat|copy|move`; path-like parameters take files only, never text.
- [x] Phase 2 (part 2): `x-pai-kind: file` manifest keyword (schema + model); plan-time file checks in planner and verifier; prompt v1.2.1 file guidance.
- [x] Phase 2 (deferred to Phase 3): the server `ArtifactStore` arrived with staging to the server (Phase 3, part 2).
- [x] Phase 3 (part 1): cross-device staging through the transfer relay, approval-gated (`transfer/staging.py`, `orchestration.task_reference_file_staging`, off by default).
- [x] Phase 3 (part 2): staging to the SERVER (`transfer.stage`, `ArtifactStore`, `artifact.inspect` as the first server-side file consumer).
- [x] Image input: `LLMMessage.images`, `image.describe` (`src/pai/vision/`, design section 25). Follow-ups: images from the chat box, vision for agents, shrinking big photos before sending.
- [x] Server-produced files, and files going from the server to a device.
- [x] `config.orchestration` is passed to `TaskOrchestrator` (`app_context`). Now applied from config.yaml: reply token cap 500 (was 800), memory recall 10 (was 5), larger memory block and goal trace. Still unread (listed in `tests/orchestration/test_orchestrator_config_wiring.py`): `max_concurrent_tasks`, `task_timeout_seconds`, `enable_task_retry`, `retry_delay_seconds`, `max_task_retries`, `enable_reflection`.
- [ ] Once references exist: `pai.causal` maps `inputs` to `data` nodes with `PRODUCED` / `CONSUMED` edges (real data lineage) and the analyzer gets "empty or wrong upstream value" rules.
- [x] The open questions in section 17 of the design doc are settled (see there).
- [ ] **Relax `$ref` bans per parameter** (design section 9.3/9.4 asks only for once-only approval or `x-pai-no-ref`; code bans whole families: `NO_REF_FAMILIES` in `planning/references.py`). Default stays denied; everything below is an explicit allow-list entry. Not started; nothing here changes `shell.`, `input.`, `keyboard.`, `computer.`, `agent.`, `chat.` or device-choosing parameters.
  - [ ] Base: a `REF_SINKS` table `(capability, param) -> RefSink(kind, producers, force_once)` checked at the top of `ref_denied` (before the family and `BOUND_PARAMETERS` bans). Decomposer, verifier and scheduler already call `ref_denied`, so all three stages pick it up. Run-time value check per `kind` in `DAGScheduler._resolve_task_references` (int > 0, docker name with the same regex as `docker_server`, file handle, ISO time); a value that fails the check fails the task.
  - [ ] `force_once`: the scheduler adds the parameter to `metadata[TAINTED_INPUTS_KEY]` even when the producer is trusted (same as the server-file `transfer.send` case), so the dialog offers once only, `can_bind_params` is false and no remembered grant or pre-approval covers it. No `TaskManager` / `SecurityManager` change expected. Check this is true with a test.
  - [ ] 1. `transfer.send.path` from a `files.list` entry handle (`planning/artifacts.py` `listing_entry_handle`). `to_device` stays literal; the scheduler sets `from_device` from the handle's device. First check that `is_file_param("transfer.send", "path")` is true and how `FileStager` interacts. Folder rules still apply on each device.
  - [ ] 2. `process.kill.pid` (integer) and `docker.start|stop|restart.container` (validated name), once only. The dialog needs context (process or container name in `confirmation_reason`), not a bare number.
  - [ ] 3. `schedule.create` time fields and `watch.create` pid / log-path handle. Read both capability schemas first. The action payload a schedule runs later stays literal. A scheduled plan with a reference into an approval-requiring capability stays rejected (design 9.6).
  - [ ] Choosing a device by rule ("least busy server", "any server device") is NOT a reference: separate work in `DeviceSelector`, device parameters stay literal.
  - [ ] Planner prompt: new `goal_decomposition` version describing which parameters may take a reference (follow "Prompt Versioning" in CLAUDE.md; update `tests/prompts/`); update design doc section 9.4 and add an implementation-notes section.
  - [ ] Tests: allow-list entries accept a valid value in `tests/planning/test_task_references.py`; a free-text pid, a container name with shell characters, a non-handle path and any capability outside the table are still denied (all three stages); `tests/planning/test_task_taint.py`: a trusted producer into a sink still forces once only and offers no "remember"; extend `tests/security/test_builtin_safety_consistency.py` if it covers these capabilities.
  - [ ] Work on a feature branch (not `main`); `references.py`, `output_shapes.py` and their tests have uncommitted edits right now, so check for overlap first.

### Task data flow: proposals taken from `design_docs/01_orchestration/dag_planner/typed_dataflow_proposal.md` (designs: `task_references_design.md` sections 27 and 28)
Source: a proposed "typed dataflow and artifact management" rewrite. We keep `$ref`, taint and the approval rules and take only the parts below. Order = suggested order. Work on a feature branch; every item stays behind a flag (default off) like the rest of task references. Each item says what to DO; "design first" means write the design section before code.

- [x] **0. Committed** on a feature branch (not `main`): the proposal doc with its decision record (`task_references_design.md` section 29: what we accepted, what we rejected and why), sections 27 and 28, the `*` projection and its tests, and the shell planner doc as future work.
- [ ] **1. `*` projection follow-ups** (done: runtime, shape check, tests, design section 28).
  - [ ] Teach it to the planner: new `goal_decomposition` prompt version (current v1.3.1 when written), explain `/results/*/field` with one example, shown only when `task_references` is on. Follow "Prompt Versioning" in CLAUDE.md (new `.j2`, `_meta.yaml` `versions` + `current`, update `tests/prompts/`).
  - [ ] Add a planner test (`GoalDecomposer._normalize_tasks`): a `*` path into an `array` parameter is accepted, into a `string` parameter is rejected while planning, for a producer that declares an array shape.
  - [ ] Check `PlanVerifier` and the admin trace view show `*` paths unchanged (they should: the path is just a string); add one assertion if either rewrites paths.
- [ ] **2. Fan-out step A: `foreach` + `$item` + `aggregate: collect`** (design section 27, phases A). Only capabilities that never ask first. Do:
  - [ ] Config (must exist in the `Config` model, `pai-validate-config`): `orchestration.task_foreach` (default off, needs `task_references`) and the security settings next to `input_grant_scope` in `security.authorization`: `foreach_max_items` (20), `foreach_max_concurrency` (4), `foreach_max_per_plan` (2), `foreach_batch_max_risk` (`medium`; enum `low|medium|high`, never CRITICAL). Add them to `docs`/`config/config.yaml` comments and the admin Settings editor shows them automatically. Apply them from config in `app_context`.
  - [ ] `planning/references.py`: parse `foreach` and `{"$item": "/pointer"}` (whole value only, no nesting); `aggregate` keyword on a `$ref` (`collect` only in A). New codes: `foreach_not_a_list`, `foreach_too_many`, `foreach_needs_confirmation`, `foreach_item_outside_foreach`, `reference_needs_aggregate`.
  - [ ] Planner (`GoalDecomposer._normalize_tasks`) and `PlanVerifier`: all rules of section 27.5 (producer exists, path is an array in the declared shape, `no-ref` families and `BOUND_PARAMETERS` can never be fanned out, no nested `foreach`, at most `foreach_max_per_plan`, `requires_confirmation` capability rejected with `foreach_needs_confirmation`, `$ref` to a fanned-out task needs `aggregate`).
  - [ ] `DAGScheduler`: in the launch loop treat a task with `foreach` as a virtual parent (do not call `run_one` on it); expand into children `<id>#<i>` when the producer completed (copy spec, resolve `$item`, drop the producer from `depends_on` only if it was added for the list); add each child to `task_map` AND `run.nodes` (`DagNodeSnapshot`), or the child never shows in the admin DAG view; per-fan-out semaphore inside the global one; parent completes when all children finished, `outputs[parent]` = ordered list of child outputs with gaps `{"_error": code}` (`partial` policy); parent has no future, so kill/cancel of the parent cancels its children. List over the cap fails the parent with nothing started. An empty list completes the parent with an empty aggregate (a consumer then fails `reference_unresolved`, as today).
  - [ ] Taint: if the producer is tainted every child is tainted; the aggregate is tainted (extend the `tainted` bookkeeping in `run_one`/completion).
  - [ ] Idempotency key per child `request_id:<id>#<i>` plus a hash of the resolved inputs; confirm `_runtime_ids` (prefix match on the key) finds children (it was NOT read).
  - [ ] Events and traces: new `dag.expanded` event (`parent`, `items`) rather than changing `dag.started.task_count`; `dag.foreach:<id>` span (`items`, `cap`, `concurrency`, `ok`, `failed`, `skipped`); child spans carry `foreach = {parent, index, of}` and the usual `inputs` records (never values); add a line for `dag.expanded` in `api/admin/static/js/state.js` `summarizeEvent`. The Flutter app ignores `dag.*`, so each child shows as its own task row without an app change.
  - [ ] Schedules reject `foreach` like `$ref` (`ScheduleValidator.preflight`). Agents never get `foreach`.
  - [ ] Prompt: new `goal_decomposition` version teaching `foreach`/`$item`/`aggregate` (after item 1, or in the same version), shown only when `task_foreach` is on; `tests/prompts/`.
  - [ ] Tests (section 27.14): `tests/planning/test_task_foreach.py` (verifier rules, expansion order, concurrency never above the cap, empty list, over-cap fails with nothing started, partial gaps in order, retry reuses resolved items and does not re-fan-out), taint through children and aggregate (`tests/planning/test_task_taint.py`), a hostile long list stops at the cap, `shell.exec` cannot be fanned out, a scheduled plan with `foreach` is rejected, trace holds hashes only. Update `CLAUDE.md` ("Task references" section) and the design doc implementation notes.
- [ ] **3. Fan-out step B: batch approval** (design section 27.7). Needed before a capability that asks first can be fanned out. Do:
  - [ ] Policy is DECIDED (owner): a security setting, `security.authorization.foreach_batch_max_risk` (default `medium`). A capability above it is rejected in `foreach` at plan time (`foreach_risk_not_allowed`, message names the setting); at `high` it uses the same once-only batch gate (no remember, no binding). Verifier and the gate both read it; test all three values.
  - [ ] New built-in `foreach.approve` (family registered in `builtin_plugin_list.py`, `requires_confirmation`, `output=` declared, explicit entry in `security/risk/registry.py`; `tests/security/test_builtin_safety_consistency.py` and `tests/orchestration/test_builtin_quality.py` must pass).
  - [ ] `DAGScheduler`: build `h_i = sha256(capability + canonical JSON of resolved parameters)` per child, run the gate task through `TaskManager.run` with `tainted_inputs` set (so `confirmation_info` offers ONCE only), on approval register `BatchApproval(gate_task_id, user_id, request_id, capability, remaining: Counter[h_i])` in `TaskManager`; on decline fail the parent `foreach_declined`.
  - [ ] `TaskManager._confirm_gate`: new branch BEFORE the tainted check; passes only if the registered approval matches user, request, capability and the hash of the child's FINAL parameters is still in `remaining` (decrement, audit "approved by batch <id>", span `outcome: batch`). Anything else falls through to the child's own dialog. The registry is memory only (a restart makes children ask one by one).
  - [ ] Reject at plan time a fan-out whose children need file staging (their `transfer.send` dialogs are not covered).
  - [ ] Tests (section 27.7): one dialog approves exactly N children; decline runs nothing; changed parameters ask again; a hash cannot be used twice; a forged `metadata["batch_gate"]` is ignored; tainted fan-out is once-only with no "remember"; another user's or request's approval refused; restart makes children ask; voice cannot confirm the gate task.
- [ ] **4. Fan-out later steps** (section 27.11 C and D): `concatenate` aggregator, `"on_error": "all_or_nothing"`, per-item file outputs (each child's file handle and staging), plan-level progress (`dag.foreach` frames) in the app (optional; the app ignores `dag.*` today), conditional edges (`run_if`: run a task only if one dependency completed or failed; deferred from the proposal), admin DAG view grouping of children, causal graph nodes per child and `/why` wording ("item 3 failed"). Per-item retry rule: only when the manifest says `retryable` (`manifest_retryable`), never after a denied or declined outcome.
- [ ] **5. Per-attempt execution ids** (design first). Today one runtime task per spec id and the idempotency key is `request_id:spec_id`. Do: write a design section for an attempt number on the runtime task (`request_id:spec_id:attempt`), keeping "a retry reuses the resolved parameters", never overwriting an earlier successful result, and showing attempts in the trace and admin task view. Start from `tasks/manager.py` retry code and `DAGScheduler._runtime_ids`. Needed by items 6 and 8.
- [ ] **6. Stored output record** (design first; light version of the proposal's "output manifest"). Do: extend `TaskValue` / `describe_output` (`src/pai/tasks/values.py`) into a persisted record per completed task (kind, size, sha256, media type, file or artifact id, attempt, source request and spec id; NEVER the value), with a repository and a retention rule. No new state machine and no staged publishing. Reuse it for traces, the admin task view and `/why`.
- [ ] **7. Spill large values to the `ArtifactStore`** (section 3 of the design, "Inline vs spilled", still unbuilt). Today a value over `MAX_INLINE_BYTES` (64 KiB) fails `reference_too_large`. Do: a producer's text/json/list over the limit becomes a server artifact (`transfer/artifacts.py`, per-user, TTL, sha256) and the consumer receives it through the file path (a file parameter) or a size-limited read; decide which consumers may take it (never a prompt: it would be cut). Tests: over-limit value spills, owner-only, TTL cleanup, trace holds hash only.
- [ ] **8. Queryable provenance** (after 5 and 6). Do: store, per resolved input, consumer request/spec/attempt, source request/spec/attempt, param, path, kind, size, sha256, untrusted flag (the `inputs` record that `dag.task` spans already carry, plus ids); expose through an admin route and let `pai.causal` use it for `PRODUCED` / `CONSUMED` edges and the "empty or wrong upstream value" rule (the existing "Once references exist" bullet above). No values stored, only hashes.
- [ ] **9. Wider declared output shapes** (ongoing; see "Still undeclared" above). Plan-time checking of `$ref` and `*` paths only works for producers that declare `outputSchema`. Do: declare the shapes of the capabilities that other tasks are most likely to read (web search results, document search, browser results first), each a new plugin patch version (`scripts/bump_plugin.py`), and consider a test that fails when a capability whose result is referenced in the prompt examples has no shape.
- [x] **Decisions (owner, 2026-12-11)**: batching HIGH-risk capabilities is a security setting the owner chooses (`security.authorization.foreach_batch_max_risk`); the default limits are accepted (20 items, 4 concurrent, 2 fan-outs per plan, risk `medium`); the proposal doc is committed with its decision record (`task_references_design.md` section 29); the shell planner is kept as future work.
- [ ] **Future work (do not start yet): shell-style script planner** (`design_docs/01_orchestration/dag_planner/shell_script_planner_design.md`, committed as future work). Revisit only after the task data flow items above are done (fan-out at least); its Phase 1 shadow-mode measurement decides whether it is worth building.
- [ ] **Explicitly NOT taking from the proposal** (so nobody re-opens it): a separate `input_bindings` block, automatic cross-device transfers with no approval prompt (our rule: every transfer asks), full Data Resolver / Artifact Manager services, the 12-state task machine and 11 new tables, S3 and other storage backends, planner-written transforms or JSONPath selectors, required input/output contracts for every plugin.

## Resource-aware routing and reporting (follow-ups of PAI-ORCH-016 and PAI-DEV-021)
- [ ] Turn the shadow scorer into real routing behind a flag (`orchestration.resource_routing: on`), after the shadow log has real data and its picks look right. Design: `design_docs/01_orchestration/resource_aware_routing.md`.
- [ ] Manifest hints for plugin resource needs (for example a plugin that needs a GPU or much memory), used by the scorer after the hard checks.
- [ ] Keep in-flight task counts on the server (today they come from `DeviceExecutor.in_flight_count`, in memory per process).
- [ ] Detect metered networks and battery on macOS and Windows (desktop agents report `network.kind: unknown`, `metered: null`).
- [ ] Export the presence and resource history (CSV or JSON, owner or admin).
- [ ] Look at the admin Devices "Routing: resource scorer" card with real decisions (`orchestration.resource_routing: shadow`); it was restyled against mocked data only. Tune the green/amber cutoffs of its figure tiles (`kpis` tones in `static/js/shadow_routing.js`: agreement 80% and 50%, 25% missing data) once real figures exist.

## Resource ordering (follow-ups of PAI-ORCH-026, `design_docs/01_orchestration/dag_planner/resource_locking.md`)
Built: steps of ONE plan that touch the same file are ordered behind `orchestration.resource_locks` (on by default since 2026-12-15, ISS-0330). These four are known gaps, not needed for it to work; each leaves the ordering incomplete, never wrong.
- [ ] **Locking across requests.** Two requests of one user (a chat request and a schedule, say) can still race on one file. Needs a per-user, per-device lock table that outlives a run, plus deadlock handling and a rule for who waits. Build only if the race is seen in practice.
- [ ] **Paths known only at run time.** A path that comes from a `$ref` (for example an entry of a `files.list`) has no key at plan time; only its `$ref` edge orders it. Cheap first step: treat two writers that take paths from the same listing as conflicting.
- [ ] **Aliases and case.** Paths are compared as text: a symlink, bind mount, `~` or relative path can name a file the server treats as different, and `/Data/A` vs `/data/a` are not folded on Windows or default macOS. The device's folder rules stay the real boundary, so this affects ordering only. Needs the device to report a resolved path (or a per-platform case rule).
- [ ] **Non-file resources.** Only `kind: path` exists. Notes, documents and schedules can race too; each needs its own declaration and key (`resources[].kind` is there so one can be added without a new mechanism).
- [x] **Live-planner comparison before turning `orchestration.resource_locks` on** (done 2026-12-15 with tiers 0 and B; default now on, ISS-0330). Run `tests/planning/live` against a real model (`PAI_LIVE_LLM_URL`, key from `.env`) with prompt v1.3.8 and v1.3.9 (`PAI_LIVE_PROMPT_VERSION`), several runs each (a model is stochastic), and check the planner still produces plans the verifier accepts and orders a write before a read of the same file. Needs a model endpoint. Only then consider the flag default-on.
- [ ] **Android `files` declares `resources`.** `files_server` 1.1.6 and `files` 1.2.2 (Linux) declare them; Android `files` 1.1.x does not and relies on the code table (`FILE_FALLBACK` in `planning/resources.py`). Do it with the Android port listed under "Plugin capabilities" (`files@1.3.0` android), and keep `test_newest_file_plugin_manifests_declare_the_same_resources_as_the_fallback_table` passing.

## Planner safety checks (follow-ups of ISS-0331..ISS-0333, `design_docs/01_orchestration/dag_planner/plan_checks.md`)
- [ ] Mark `askIfUnspecified: true` on Android `camera.record` `lens` (needs `camera` 1.0.9 android) and decide for the Linux camera's `lens` (a laptop usually has one camera, so probably not).
- [ ] Prompt shrink batch: drop prompt rules RULE-04b, ASK-02's marker clause, ASK-06 and DEV-05 to one clause each now that code enforces them (removal order in the prompt rule sort, batch 0 done).
- [ ] Planner retry hints (left to the branch changing `planner.py` file hints): `REFERENCE_DENIED_HINT` says "save it with files.write at a path you write", which for a file only a listing can find invites an invented path (prompt rule MIS-04); the FILE_FROM_TEXT hint in `Planner.create_plan` says "agent.start ... otherwise ask" without `plan.continue` (prompt rule PATH-05). Both should name `plan.continue` when it is offered.

## Restart handling: three features today, merge and split later (PAI-ORCH-025, `design_docs/01_orchestration/execution_engine/durable_state.md` section 4a)
Today there are three pieces for "a request was running when the server stopped": **task recovery** (`TaskManager.recover_unfinished`, automatic, per task), **plan resume** (`POST /plans/{id}/resume`, manual, per plan; it joins tasks recovery already owns since ISS-0269) and **auto-resume** (designed, flag off). They overlap on purpose for now.
- [ ] **Later (do not start before auto-resume has run for a while): merge and split.** One restart reconciler owns every step of every RECORDED plan and decides per step: finished (reuse), in flight (wait or re-send under the same key), not started (run), may already have run (ask the user). Task recovery stays but narrows to tasks with no recorded plan (schedules, agent tool calls, `execute_action`). Manual resume becomes the same reconciler for one plan on demand. Reason to wait: recovery is working code that runs at every startup; the tests in `tests/integration/test_resume_vs_recovery.py` are the safety net for the refactor.
- [x] Auto-resume of interrupted plans at startup behind `orchestrator.auto_resume_interrupted` (off, built 2026-12-13, ISS-0270): PAI-ORCH-025 5.3.
- [x] Auto-resume leftovers (built 2026-12-13, ISS-0271): capability/plugin check, built-in steps that ask first are manual, audit event, age from last activity, startup test.
- [ ] Auto-resume: check that the DEVICE still has the plugin enabled (devices are still reconnecting at startup, so it needs a wait or a retry).
- [ ] Event-log compose service and the health report of the active backend (only if NATS is run): PAI-ORCH-025 5.1.

## Context budget, prompt shrinking, rolling summary (follow-ups of PAI-LLM-009, PAI-MEM-007, PAI-MEM-008)
- [ ] Device reconnects: device `f18f743e…` reconnected twice within a few milliseconds (the log line "socket closed during setup (replaced by a newer connection)" is the symptom; ISS-0211 only quieted it). Check the `pai-device` reconnect backoff if it keeps repeating.
- [ ] Agent loop: it still trims history by characters (`HISTORY_CHAR_BUDGET`). Give it the token-based shrink (step 4 of PAI-MEM-007); it could reuse the summarizer later.
- [ ] Clamped, not shrunk: a prompt that fits but leaves too little room for a plan is only clamped, so the plan is cut off and the request ends as `ContextFull`. Shrink when the room left is under what the call needs, not only on `PromptTooLarge`.
- [ ] Other routes: the capability selector, admin AI and voice have no shrink plan; they get the clear `PromptTooLarge` error with no retry.
- [ ] Admin Traces highlight: `ctx_*`, `shrink_*` and `history_summary_tokens` are recorded on the spans but not shown in the admin UI.
- [ ] Rolling summary is deployment-wide (`context.summary.enabled`): add a per-user switch, and an admin/user view of a chat's summary. Try it with a live model (only verified against fakes) and compare summary quality across routes.
- [ ] **Deleting a chat does not forget it.** `DELETE /chat/sessions/{id}` removes the messages and the summary, but the episodic and vector memory copies and the in-process session record survive, and recall (`recall_for_prompt`) can feed them back into prompts. Delete a session's entries from episodic and vector memory and from `ExecutionContext` when the chat is deleted; add a test that a deleted chat is no longer recalled. Affects users' data.

## Chat status, direct replies and device kinds (follow-ups of #231, #232, #233)
- [ ] **Direct reply only for pure actions.** #232 shows the planner's `raw: false` answer whenever every tool succeeded, so a model that writes a made-up result ("Found 3 results") has it shown. Add a per-capability flag (for example `reply_is_static`) so only pure actions (`schedule.*`, `notes.create`) skip the reply call; prompt rule 7 is the only guard today.
- [ ] **Keep the step log with the message.** The web status log (`stepsBox` in `api/user/chat.html`) is built from the live stream and not stored, so a reopened chat shows plain task cards. Store the steps with the message (a field on `ChatMessageOut`) and render them when the chat is opened.
- [ ] **Flutter app status log.** The app does not show the `step` events yet (`POST /chat/stream`). Show the same expandable status, and check its indicator now that `plan.created` no longer sends `done` (`StatusBridge`).
- [ ] **Device kinds beyond the planner.** Only the planner prompt gets the device list (kinds, OFFLINE ones, kinds with none online). The chat-reply and agent prompts get none, so they cannot answer "which of my devices is the phone?".
- [ ] **Failed status on every path.** `TaskOrchestrator.run` sends a final `failed` status when a request raises, but a stream that closes early or a cancelled request still ends without one. Audit the ends and add a test for each.
- [ ] Phone online path of `missing_device_kind` ("notify my mobile" with a phone connected) is untested: no phone is registered on the dev backend (see "Needs a running stack or a phone").

## Admin Plugin Lab (dev only; design: `design_docs/02_plugin_system/admin_plugin_lab.md`, PAI-PLG-014)
- [ ] **Try it for real** (the tests fake the model and the device): with `admin.dev_tools: true` on a development server, run a capability on a connected device, run a long one and watch the live view (status, executor, progress, "waiting for approval", cancel), then run saved cases against the real planner model.
- [ ] Check one case with "Only offer this plugin's capabilities" ticked: the `decomposer.decompose` span should carry `only_capabilities` and the prompt should list only that plugin's capabilities.
- [ ] Two lab runs of the same capability at once can show each other's task in the live view (the watcher matches by user, capability and start time). Return the task id from `execute_action` before it waits, or tag the task with the lab run id.
- [ ] Saved cases are shared by every admin of the server (one file, no owner). Add an owner if more than one admin uses the Lab.
- [ ] Run history is in memory and lost on restart; persist it only if it turns out to be missed.
- [ ] Reuse the "Why did this fail?" panel code in the Traces tab (`views/traces.js` has its own copy of the rendering in `plugin_lab.js`).
- [ ] A "re-run all saved cases for every plugin" sweep, to catch a manifest edit that makes the planner prefer another plugin.
- [ ] Show in the admin Settings page that the Lab is on (`admin.dev_tools` + `app.environment`), next to the other dev switches.

## Verification and housekeeping
- [ ] Run everything on a real phone and a live backend: restart backend, rebuild/reinstall the Android app, reinstall files 1.1.0, grant All files access, switch on "Index documents", restart the Linux agent.
- [ ] Stop any leftover Gradle daemon (`pkill -f GradleDaemon`).
- [ ] Rotate the exposed Docker Hub token.
- [ ] Known failing tests, unrelated to recent work: `tests/memory/test_memory.py` (stale), flaky `tests/admin/test_admin_history.py`, consent `conftest` clash when directories run together, Flutter chat golden test hangs; `tests/task_events/test_task_events.py::test_route_is_registered_before_task_id_and_rejects_query_tokens` and `tests/task_events/test_task_sse.py::test_query_token_accepted_only_on_the_sse_path` fail on a clean `main`.


### Frontend
- [x] Flutter Help screen (the web Help page exists and is linked from Settings).
- [ ] Remote installation and plugin configuration is not working properly
- [x] Add slash command preview in the Flutter client (like website)
- [x] Add destination folder selector in the Flutter client for file transfers and downloads. (Send already had it; "Get" adds it for downloads.)
- [x] File transfer can be done both sides (eg. from device to server and from server to device). Add a file transfer history section in the Flutter client to view past transfers and their status. (History is the server's in-memory list, 50 finished per user: it is lost on a server restart; persisting it is a backend follow-up.)
- [x] Check security of file transfers in the Flutter client. Ensure that files are not accessible to unauthorized users and that proper authentication is in place.
- [x] Match theme across all platforms (Android, iOS, web, desktop).
- [x] Add Virtual Scrolling or Lazy Loading to the Flutter client for better performance with large lists (e.g., chat history, document lists).
- [x] Implement a dark mode toggle in the Flutter client and ensure it persists across sessions.
- [x] Ensure that the Flutter client is responsive and works well on different screen sizes, including tablets and desktops.
- [x] Profile section: make sure that the section can be closed/opend on click when the height of the form is too large for the screen, especially on mobile devices.
- [x] Currently the profile section is large scoll tab. Make sure to tab based on the top of the profile section to switch between different sections (e.g., Personal Info, Security Settings, Preferences, Devices). 
- [x] Add a "Back to Top" button for long pages in the Flutter client.
- [x] Add voice input support in the Flutter client for chat and commands, using the device's native speech recognition capabilities.
- [ ] User should be able to add files in the chat input area (drag and drop or file picker) to send files directly in the chat (e.g., images, documents). Done: file picker for text, Word and PDF files (read by the reply step, as untrusted data). Drag and drop onto the chat works on desktop and web. Not yet: images (need the vision path, #104).
- [x] Test connection is not working in the Flutter client.
- [x] Add confirmation dialogs for destructive actions (e.g., deleting a document, removing a device) in the Flutter client.
- [ ] Add images to assets folder and update the README with screenshots of the Flutter client and admin panel and website.
- [x] Replace emoji icons with proper icons in the Flutter client/ web interface for better visual consistency.
- [x] Now when we navigate between tabs it not smoothly transitions. Add smooth transitions between tabs in the Flutter client for better user experience.
- [x] Takes too time to transition between tabs in the Flutter client. Optimize the performance of tab transitions for a smoother experience.


## Documentation and onboarding (found while rewriting the README)
- [ ] Add real screenshots or a short demo recording of the admin panel and the Flutter client, then link them from the README "Screenshots" section.
- [ ] `frontend/README.md` is out of date (mentions `lib/.env`, which does not exist; the app reads `API_BASE_URL` via `--dart-define`) and contains pasted verification notes. Rewrite it.
- [ ] `scripts/run_frontend.sh` hard-codes a LAN IP; take it from an argument or env var. `scripts/run_tests.sh` does not match the CI test commands.
- [ ] `CLAUDE.md` says all tests pass in one process, but CI runs `tests/consent` and `tests/leaks` separately and ignores two stale files. Reconcile them.
- [ ] Add a one-command first-run helper (generate `.env` secrets, create the first admin) so the "Quick start" needs fewer manual steps.
- [ ] Document the `main` vs `voice-enabled-features` branch roles in one place (`docs/developer_guides/contribution.md` says the latter is the integration branch; workflows trigger on both).
- [ ] Run the signed-update flow end to end on a real device and document the result; the key setup is still a manual one-time step.
- [ ] `src/pai/security/README.md` calls the base package "not a production security boundary yet": list what is needed to change that.

## Roadmap: major features
Three larger pieces of work. Ideas 1 and 3 share the event log: every memory/fact change is an event.

### 1. Local-first distributed PAI
- [ ] **Daemon per device** (phone, laptop, home server): local store plus an append-only event log; no central server.
- [ ] **Sync**: devices exchange logs directly (Tailscale or libp2p). Each event carries a device ID and a Lamport or hybrid logical clock, so merging is deterministic.
- [ ] **CRDTs** (Automerge or Yjs) only for fields edited concurrently (notes, preferences).
- [ ] **Router** per request: local model (small Qwen/Llama via llama.cpp or Ollama) vs cloud model, using task difficulty, a confidence score and a privacy tag. Data tagged private never leaves the user's devices.
- [ ] **Tools over MCP** with per-tool permissions (allow / ask / deny), an audit log, and per-device scoping (the laptop has files the phone does not).
- [ ] **Hard parts**: offline and reconnect, conflicting memory edits, key management (E2E encryption between devices).
- [ ] **Demo**: ask on the phone, the agent uses memory written on the laptop, and it works with Wi-Fi off.

### 2. Eval and replay harness
- [ ] **Record**: wrap model and tool calls to capture a full trace (prompts, responses, tool inputs/outputs, latencies, token counts).
- [ ] **Replay** with recorded tool outputs for deterministic runs; change only the prompt or the model and see what shifts.
- [ ] **Checks**: assertions (right tool called, output matches a schema), LLM-as-judge for fuzzy quality, trajectory metrics (steps, cost, loops).
- [ ] **Regression gate**: a CLI that runs the suite and fails in CI if success rate or cost worsens beyond a threshold; simple old-vs-new trace diff view.
- [ ] **Test cases from real PAI sessions**: a "promote this trace to a test" command.
- [ ] **Deliverable**: small open-source package whose README shows a real regression it caught in PAI.

### 3. Temporal-graph memory and RAG benchmark
- [ ] **Memory model**: facts as nodes and edges with `valid_from`, `valid_to`, source and confidence. A changed fact closes the old edge instead of overwriting it.
- [ ] **Hybrid retrieval**: vector search + graph traversal + time filter (e.g. "where did I live last year?" resolves via the time filter).
- [ ] **Baselines**: vector-only RAG, vector + recency weighting, optionally Mem0 or Zep (Graphiti).
- [ ] **Benchmark**: LongMemEval and LoCoMo, plus a small own set on knowledge updates, contradictions and temporal questions; report accuracy by question type, not just overall.
- [ ] **Link to PAI**: this is PAI's memory layer; map the idea 1 event log onto it (every fact change is an event).
- [x] Known failing tests: all fixed (stale memory test rewritten, model-name test, admin history cache, consent `conftest` import, leak tests, the Flutter Plugins/voice/chat goldens, analyzer clean). See CLAUDE.md "Tests" for what to avoid.

## What is left (as of 2026-12-09)

### Backend (can be done without a running stack)
- [ ] Trace privacy: the same check for the future `inputs` record, once it exists.
- [ ] Request-failure explainer: an optional language-model explainer for "why did this fail". It needs a new versioned prompt, the prompt guard, and counting in the user's usage.
- [ ] Planner replay: replay the planner step for a recorded request. This needs the planner call, the capability catalog shown to the planner, and the resolved model and route recorded at run time.
- [ ] Planner prompt size: send full parameter schemas only for the chosen capabilities.
- [ ] Capability retrieval: an embedding ranker, as a follow-up to the word-matching one. Turning on `capability_retrieval` and comparing traces needs real traffic.
- [ ] Transfers: transfer state is held in memory, so a server restart cancels in-flight transfers. There is also no free-space check before receiving, and folders and files over 1 GiB are unsupported.
- [ ] Watches: `watch.create` has no decision yet on whether it should ask for approval.
- [ ] Task-reference follow-ups:
  - [ ] tainted text reaching actions that don't ask, such as `notifications.send`
  - [ ] an `x-pai-no-ref` manifest keyword
  - [ ] causal data lineage
  - [ ] shape declarations for `input.*`, which nothing reads, so low priority

### Needs your decision
- [ ] Saved settings on reconnect: should a device apply the server's saved plugin settings even if a live settings update was refused?
- [ ] Retrying a cut-off agent call: automatic retry for safe read-only calls? Today the resumed model is only told the call was interrupted.

### Needs a running stack or a phone (cannot be verified in the sandbox)
- [ ] References flag: turn on the task-references flag and compare real traces.
- [ ] Real search relevance: with the embedding model on real documents.
- [ ] PDF extraction on Linux: `pypdf` is not installed in the sandbox, so it is untested.
- [ ] Android storage writes: shared-folder writes on Android 10 and older.
- [ ] Reopen prompt and floating button: the overlay behaviour on a real phone.
- [ ] Android PDF text extraction: needs a native library.
- [ ] Notify a connected phone: sign a phone in and check "notify my mobile" plans the notification on it (only the "no phone" path was tested).

### Frontend (Flutter app)
- [ ] Notifications and settings: show `untrusted_inputs` in the approval dialog, open the agent screen from a push, and show a corrupt-settings notice from the device.
- [ ] Reports and chat: a crash-reports screen, a screen for one's own failed requests, and images in the chat box.
- [ ] Watches: an app screen for them, plus Android and Linux-app support.
- [ ] Transfers: a "send a file" button with a file picker.

### Larger infrastructure work
- [ ] Auto-update: a signed webhook with rollback for the server, `pai-device` self-update with crash-loop detection, app updaters, and an `update.available` broadcast.
- [ ] Release pipeline: extend it to cover the runtime, not just plugins.

## Skills (PAI-ORCH-023)

Design: `design_docs/01_orchestration/skills.md` (proposed, nothing built). PAI-provided built-in skills as files in the repository, user forks and user-created skills, selected per request and shown to the planner as bounded data; a skill never grants authority.
- [ ] **Backend slice 1:** `skills/<id>/SKILL.md` loader, `skills` / `skill_versions` tables, store, linter (unknown capability, size, secret-like text), keyword selector with a token cap, SKILLS block in a new `goal_decomposition` prompt version (and the agent ReAct prompt), trace attributes, `skills.enabled` off by default, tests including a "no authority" test.
- [ ] **Backend slice 2:** `/skills` API (CRUD, fork, reset to default, dry run, versions and diff), `/skills` slash commands, upstream-update diff for forks, outcome counters (`skill_stats`).
- [ ] **Admin and app screens:** admin Skills tab (usage, failures); Flutter Skills screen (separate PR, needs the Flutter SDK).
- [ ] **Later:** admin-shared skills, "save this run as a skill" (draft from a completed plan, user-reviewed), model-assisted refinement from failed traces (diff the user accepts), optional link from a skill to an HTN method, import from a file/URL once untrusted-skill handling exists.
- [ ] **Decide first:** are admin-shared skills in the first version? Built-ins only as repository files (proposed) or also admin-editable at run time? Should a skill's `parameters` drive `chat.ask` automatically?
## Planning, execution and recovery: what is NOT built yet (follow-ups of the planning-engine audit)

Everything the audit asked for that is not listed here shipped (PRs #251 to #310). These are the parts that were
deliberately left out, each with why and what would be needed. Nothing here is a known regression.

### Features
- [ ] **`monitor_server` plugin (a real long-running task).** Only `camera` declares `long_running` / `stream` capabilities today; every other plugin is `one_shot`, so the long-running path (cancel, disconnect grace, late results, no deadline) is exercised by one plugin only. Build a small stdlib-only server plugin (`deviceTypes: [server]`, `plugin_registry/plugins/monitor_server/1.0.0/linux/`) with e.g. `monitor.until` (sample CPU / memory / disk until a threshold or a time limit, `taskType: long_running`, `cancel: cooperative`) and a stop. Needs: manifest + artifact, a bounded sampling loop that honours cancel, `server.read` permission, tests with a fake clock. Deferred by the owner.
- [ ] **Amend a goal that is already ACTING.** `orchestrator.busy_session_policy: amend` only replaces a goal still being planned; a message sent while the earlier goal runs waits (bounded). Editing a running plan is unsafe, so the design is a *delta replan*: the new message plus the results so far go to the planner (the staged-planning `stage_results` data block), which may only ADD steps or REPLACE steps that have not started; finished and irreversible steps are never touched; every new step is tainted (asks again, once-only), like replacement steps in `planning/recovery.py`. Needs: a "delta" prompt section (new prompt version), a guard that refuses any change to a started step, and tests with a fake planner.
- [ ] **One-tap resume of the steps skipped before a late success.** When a device's late result turns a failed task into completed, the user is told which dependent steps never ran (`orchestration/late_result_notice.py`) but must ask again. A button/command would need: `POST /plans/{id}/resume` to accept a plan whose only failure was reconciled (today only `interrupted` plans), `latest_completed_outputs` to count a `completed_late` attempt as reusable, and the resume to keep normal approvals and taint.
- [ ] **Postcondition re-check for a late result.** `TaskManager.accept_late_result` trusts the device's late success; a capability with `postconditions` is not verified again (the normal path does verify, `tasks/verification`). Run the same checks before moving FAILED -> COMPLETED and keep the task failed (with the reason) if they do not hold.
- [x] **Heartbeat lease for a silent device.** Built: the device reports its running tasks after a reconnect (ISS-0257, #292) and every WS heartbeat carries them so a connected device that lost a task is found (ISS-0258, #293). Nothing left here.

### Design work that needs a decision first
- [ ] **HTN method libraries (hierarchical task networks).** Reusable decompositions ("deploy = test, build, push") the planner could pick instead of inventing steps. Not built because it needs a place to author and review methods, and the planner already handles the goals seen so far with staged planning and replanning. Decide on the storage (YAML next to plugin manifests?) and who may add one (a method is trusted structure; it must not be writable from model or tool text).
- [x] **Automatic resume at startup.** Built behind `orchestrator.auto_resume_interrupted` (OFF; ISS-0270, #310): only plans THIS restart interrupted, with eligibility rules and a per-start cap. Left: decide whether to turn it on (see "Decide the defaults" below) after watching it on real restarts.
- [ ] **Backend replicas.** Everything assumes ONE backend process (in-process claims, per-file locks, the scheduler, idle-stop sweeps). Running more than one needs a leader lock (Postgres advisory lock or `SELECT ... FOR UPDATE SKIP LOCKED`) for schedule firing and sweeps. The database already enforces the important invariants (unique idempotency key, conditional task updates).
- [ ] **Usage-limit race.** `UsageGuard.check` and the spend are separate steps, so parallel calls can overshoot a limit slightly. Soft by design; only fix (atomic reserve-then-settle) if a hard limit is needed.

### Rollout and measurement (code exists, data does not)
- [ ] **Resource routing is `on` without field data.** It shipped after a seeded simulation (`scripts/compare_resource_routing.py`: poor picks 1020 -> 582 of 2000), not real traffic. Read `GET /system/routing/shadow` (agreement, stressed_choice, outcomes) on a real fleet and re-tune `WEIGHTS` / `ACT_MARGIN` in `orchestration/resource_scoring.py`; `resource_routing: "shadow"` is the one-line rollback.
- [ ] **Decide the defaults of the opt-in features** after real use: `orchestrator.busy_session_policy` (ships `allow`; `amend` replaces a goal still being planned), `staged_planning` (live test: the model solved every discovery goal in one plan, 0 of 3 used `plan.continue`), `replan_on_failure`, `plan_lessons`, `capability_retrieval`.
- [ ] **Verify the Flutter changes made without an SDK.** `chat_screen.dart` / `models/chat.dart` ignore a `superseded` reply and treat it as terminal; they were never compiled. Run `flutter analyze` and `flutter test test/ui test/chat`, add a widget test (a `done` event with status `superseded` adds no assistant bubble), and decide how `queued` ("Waiting for your previous request to finish...") should look.

### Left over from the audit brief (checked against the brief on 2026-12-13; each was left out on purpose)
- [ ] **Executed compensation and rollback.** Only `undoHint` exists (manifest field, text in the reply after a failure; ISS-0265, #300) and no plugin declares one yet. Next: (1) add hints to the plugins where an inverse exists (`files` move/copy, `notes`, schedules), (2) a `compensates` capability a hint can name, run only through the normal path (authorization, confirmation, taint) after the user says yes, never automatically. A real rollback is not planned: most device actions have no reliable inverse.
- [ ] **Goal entity with success criteria, and goal-level verification.** A goal is just the request today (`plans.goal_id` = request id); the final reply is written by the model from step results. Needs: a small `goals` row (normalized objective, constraints, success criteria written at planning time), a deterministic check of the criteria after the last stage (file exists, step output matches a shape), and a "did this achieve the goal?" result next to the reply. Milestone-level checks come with it (the `milestone` label already exists on steps).
- [ ] **Model-based (semantic) verification of a step.** Postconditions are deterministic only (#266). A model judge for fuzzy outcomes ("the summary covers all five papers") must read tool output, so it needs the untrusted-data path (`llm/guarded_call.ask_about_untrusted`), a cost cap and an opt-in per capability.
- [ ] **A strategic planning layer / real hierarchical planning.** Today: optional `milestone` labels plus staged planning (flag off). A separate "what" planner that proposes milestones and a "how" planner per milestone would add a model round trip per goal; build only if long goals show the single planner losing the thread. Related: HTN methods (above) and contingency lists ("try direct download, else browser, else ask").
- [ ] **Reacting to changes in files, browser or devices, and to a goal that is already acting.** Watchers cover processes and logs only; a message that arrives while a goal is acting waits (see "Amend a goal that is already ACTING").
- [ ] **Artifact entity.** Outputs live in `task_attempts` and files in the `ArtifactStore` with sidecar metadata and a checksum (#265, #308). A table with schema, `validation_status` and versions would duplicate both; add only if two consumers need to pin one version of an artifact.
- [ ] **Task priority.** `Task.priority` exists but nothing reads it. Make the scheduler (per-user cap, per-device queue) pick higher priority first when queues form; until then it is a stored label.
- [ ] **Tracing gaps:** the causal edge `EXECUTED_ON` is still "reserved" (`causal/models.py`), and task spans carry the plan id but not the plan version. Add both when someone needs "which device ran this in plan v2" from a trace (the request timeline, `GET /plans/{goal_id}/timeline`, already shows versions).
- [ ] **One field for the four task states** the audit asked to tell apart (never started / started with unknown outcome / done but result not saved / done and verified). They are derivable from the status, attempt rows and `metadata.may_have_run`, but there is no single named field or API view.

### Small known gaps
- [ ] The planner's `chat.ask` question can leak an internal capability id to the user (seen live: "What path should I use for files.delete? ..."). Tighten the `chat.ask` rule in the planning prompt (new version) and add a live assertion.
- [ ] The device outbox skips a result larger than 256 KiB (`pai_device/outbox.py`), so a big result lost on a dropped connection is not resent. Either spill it to a file and send a reference, or accept and document the limit in the capability docs.
- [ ] A `result_ack`-less (older) backend leaves every result in the device outbox until the 24 h limit and resends them on each reconnect (bounded at 50). Harmless; version the frame or skip the outbox when the `connected` frame does not announce acknowledgements.

## Remaining work from the row-by-row audit of `problems.md` (2026-12-13)

Every row of `problems.md` was checked against the CODE and tests by four read-only passes (goals/DAG/lifecycle, device/server, resources/security/UX, scenarios/principles). Rows not listed here are COVERED. Several rows rest on targeted greps, not a full trace: check the code before you build. Already tracked elsewhere in this file: resource-lock follow-ups, restart reconciler, auto-resume device check (see their sections). Order inside a group is rough priority.

### A. Goal change during execution (the largest gap: sections 1, 5; scenarios 3, 13, 14; item 6 only did whole-plan cancel/resume)
- [ ] Goal entity and immutable versions (today `goal_id` = request id, no version, no change record; scenario 3 PARTIAL).
- [ ] Goal interpreter: classify a new message against the active goal as new / modify / clarify / cancel (`fast_route.py` and `pending_question.py` exist, no classifier against the active goal).
- [ ] Goal-diff and plan reconciliation: map the old DAG onto the new goal (keep / cancel / invalidate / reassign / regenerate); change of output format, one step, device, priority.
- [ ] Execution impact analysis with interruptibility classes: stop now, stop at a checkpoint, cannot interrupt, already irreversible (today: hard cancel, `sideEffects: irreversible` used only by auto-resume).
- [ ] Publish the reconciled plan to the scheduler and devices; states intent received / interpreted / accepted / reconciled / applied.
- [ ] Extend or prune a running DAG from a user message (today only while PLANNING, `busy_session_policy` default "allow"); goal-driven pruning (only manual per-task cancel).
- [ ] Conflicting goals detection; persistent goal constraints across turns (context loss is PARTIAL).
- [ ] Workflow entity grouping goals; separate workflows within one session (scenario 13 PARTIAL).
- [ ] Goal prioritization and rescheduling: `TaskPriority` is stored and never used for scheduling; no priority inversion handling, preemption or fair queue / aging (also 4.1).
- [ ] Version-aware invalidation: when an input changes, mark dependent outputs stale (MISSING). Replan does not dedup against completed work (only against identical failed calls); stable task ids across revisions by semantic match.
- [ ] Planner: explicit hierarchy / task-count budget (overplanning); semantic completeness check beyond the keyword rules in `coverage.py`; ambiguity detector (clarification is planner-driven only). Voice partial vs final utterances were not audited.

### B. Resources and scheduling (sections 2, 4.1, 6; scenarios 8, 11, 14)
- [ ] Cross-goal / cross-request / cross-device locks and shared vs exclusive modes (extends the resource-ordering section above); lock kinds beyond files: browser profile, camera, microphone, desktop session, shell session ownership, repository workspace isolation.
- [ ] GPU reservation and CPU capacity allocation per task; resource-aware ADMISSION (the scorer only reranks, `resource_routing` is off by default and never refuses or defers a task); storage and GPU-occupied hard checks.
- [ ] Server-wide queue depth limit and backpressure; per-device and per-user caps are OFF by default (`max_in_flight_per_device` 0, `max_parallel_steps_per_user` 0 in code).
- [ ] Live availability check at dispatch time (the router filters offline devices at resolve time only); cross-instance atomic task claiming (today single process).
- [ ] General artifact registry: versions, ACL, transfer state, validity, non-file outputs (only `FileHandle` for files and the transfer feature).
- [ ] Test for the out-of-memory then reschedule path (scenario 11): `RESOURCE_EXHAUSTED` is classified, only retries.

### C. Device side (section 3; scenarios 12, 17)
- [ ] Kill a blocked plugin: invokes run as asyncio tasks in-process, only a timeout reports failure; plugin process isolation (CPU / memory); process-id tracking and `killpg` beyond the terminal.
- [ ] Per-task resource monitoring and stdout / stderr capture.
- [ ] Mid-step checkpoints (MISSING) and device crash reconcile: in-flight invokes are lost on restart, the dedup table is in memory only (`invoke_guard.py`).
- [ ] Wire in or delete `sandbox/sandbox_host.py` and `sandbox_child.py` (dead code, hard-coded `/tmp/pai-sandbox`, a module path that does not resolve).
- [ ] Fencing tokens / lease epochs and an attempt id on result frames: a lease is only the heartbeat task report; `_reselect_device` re-sends without cancelling the old device first, so the old device can still run it; protection today is device id + final status.
- [ ] Device removed: reassign or cancel its queued tasks (revoke only stops running ones); suspend detection (only the 90 s presence expiry); live capability registry with timestamps / expiry (capabilities are static names); pause-and-wait for a disconnected device instead of failing after the 30 s grace.
- [ ] Atomic writes and integrity for a plugin's OWN file writes (only the transfer feature is checked); detect a file changed later or at a different path (sync acknowledgements).

### D. Messaging and durable state (section 4.2 to 4.4; items 7, 13)
- [ ] Event ids, sequence numbers and plan version on device frames (`attempt` is a hint only); out-of-order TASK_STARTED / COMPLETED protection; server-side event dedup (item 13 was skipped on purpose; revisit with the fencing work).
- [ ] Durable server-to-device dispatch (only recovery re-sends); durable event log with named events and rebuild-from-events (the in-memory default resets on restart; 5.1 compose service and health report); persist retry counts and cancellation requests.
- [ ] Reconciliation that compares states and checkpoints, not only existence; explicitly kill a cancelled task still running on a reconnected device.
- [ ] Spill of values over 64 KiB (ISS-0001).

### E. Security (section 7)
- [ ] Server-to-device authentication and signed task envelopes with nonce / expiry (replay: today only the idempotency key; a compromised server can send anything to every device); device keypair or mTLS instead of a JWT in the WebSocket query string; the WebSocket auto-registers an unknown device for any valid JWT.
- [ ] Short-lived execution credential: `security/tokens/issuer.py` (HMAC, 300 s) is not sent in the device invoke frame and the device does not validate it.
- [ ] Durable audit store (today in memory, 10 000 events, lost on restart); secret vault or keyring (only redaction).
- [ ] Per-invoke revocation check (today at WebSocket connect, plus the new stop-on-revoke hooks); a policy blocking private phone-to-server transfers (not verified); strict data / instruction separation beyond pattern guards.

### F. Observability and UX (section 8)
- [ ] Flutter goal / plan page: nothing in `frontend/lib` calls `GET /plans/{goal_id}/timeline`. It should show goal and version, DAG, live task statuses, device per step, resource use, outputs and artifacts, logs and errors, retries and recovery, goal-change history and pending approvals.
- [ ] Timeline API: add device per step, live task state (it is derived from outcome lists), resource figures, outputs / artifact references, errors, pending approvals; a merged server and device event timeline.
- [ ] UI: per-plan progress, "device offline, will resume" state (temporary vs permanent disconnect), skip or edit a step in a running plan, "partially completed" wording checked everywhere, duplicate in-app / channel notifications (only push dedup was checked).
- [ ] Trace Overview (PAI-OBS-009): link the pending-question answer and the resumed plan traces to the request they belong to, so `GET /system/traces/{id}/chain` merges them like agent tool calls (today no stored id ties them to the first request: store the original request id on the answer and on the resumed plan's trace).

### G. Tests (section 9)
- [ ] Missing or weak scenario tests: 3 (goal change), 8 (conflicting writes: flag off, per plan), 9 (output file vanished later), 11 (OOM reschedule), 12 (plugin crash isolation), 13 and 14 (second goal / shared resource), 16 (plan identity after retry), 17 (fencing).
- [ ] Not tested at all: clock differences between devices (`time.monotonic`, no skew handling), network partitions (no both-sides-keep-working test), kill-mid-write, DB-down-mid-run, running a plugin with an incompatible version.

### H. Saga (section 12)
- [ ] Compensation executor and ledger: only the manifest `undoHint` text exists (`_add_undo_hints`); nothing runs a compensating action.


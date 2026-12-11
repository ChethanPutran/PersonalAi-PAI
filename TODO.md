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

## Plugin settings and devices
- [ ] On reconnect the device applies the backend's saved settings even if a live `plugin.config` frame was refused; decide whether that is right.
- [x] Linux device: a corrupt local settings file is set aside as `<plugin>.json.corrupt`, reported at ERROR level (once), and replaced by the server's settings after connecting; if the server is unreachable the device says the plugin runs on defaults. Open: the app does not show it (the device has no channel for a notice yet).
- [ ] Android 10 and older: shared-folder writes depend on the existing storage permission; verify on an old device.
- [ ] Confirm the Linux native files plugin really reads `PAI_FILES_ROOTS` (the `;` separator is confirmed, the reading was assumed).

## Scheduling
- [x] The planner can create duplicate schedules for one request (seen with two "Call mom" schedules). Done in `schedule.create`: an identical enabled schedule (same title, body, capability, parameters, device and time; one-shots within 60 s) is returned with `duplicate: true` instead of a second one.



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
- [x] Anomaly rules, one small testable function each: router `rejected` reasons (permission not allowed, not installed, incompatible), `candidate_count` 0, device offline or remote-use switch off in the `state.snapshot`, upstream task that completed in a few ms (nothing really ran, see `test.md` section 8), timeout, retry exhaustion, skipped-because-dependency, prompt/model version differs from the last good run.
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
- [x] Docs: README for `pai.causal` updated per step; add a recipe to `test.md` section 8.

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

### Task references (separate feature, design: `docs/task-references-design.md`)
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

## Verification and housekeeping
- [ ] Run everything on a real phone and a live backend: restart backend, rebuild/reinstall the Android app, reinstall files 1.1.0, grant All files access, switch on "Index documents", restart the Linux agent.
- [ ] Stop any leftover Gradle daemon (`pkill -f GradleDaemon`).
- [ ] Rotate the exposed Docker Hub token.
- [ ] Known failing tests, unrelated to recent work: `tests/memory/test_memory.py` (stale), flaky `tests/admin/test_admin_history.py`, consent `conftest` clash when directories run together, Flutter chat golden test hangs.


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
- [ ] Document the `main` vs `voice-enabled-features` branch roles in one place (`docs/contribution.md` says the latter is the integration branch; workflows trigger on both).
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

### Frontend (Flutter app)
- [ ] Notifications and settings: show `untrusted_inputs` in the approval dialog, open the agent screen from a push, and show a corrupt-settings notice from the device.
- [ ] Reports and chat: a crash-reports screen, a screen for one's own failed requests, and images in the chat box.
- [ ] Watches: an app screen for them, plus Android and Linux-app support.
- [ ] Transfers: a "send a file" button with a file picker.

### Larger infrastructure work
- [ ] Auto-update: a signed webhook with rollback for the server, `pai-device` self-update with crash-loop detection, app updaters, and an `update.available` broadcast.
- [ ] Release pipeline: extend it to cover the runtime, not just plugins.

# Project Status

| Field | Value |
|---|---|
| Document ID | PAI-STATUS-001 |
| Last updated | 2026-12-16 |
| Basis | All 14 modules audited by reading source and running the relevant tests; depth per module is in each module README ("not audited"). |

## Overall
PAI is a working backend (FastAPI), Flutter app and separate device agent. The documentation system was established on 2026-12-11 and
now covers every module (149 documents, 139 ids, 5 ADRs, 210 logged issues; deep second-pass audit done, coverage register in [COVERAGE.md](COVERAGE.md)). Percentages are not given: they would be invented.
No application source was changed by this work; every finding is a suggestion in [ISSUES.md](ISSUES.md).
The audit itself changed no source. Three features were built afterwards and are listed under "Recently shipped" below, with what is still unverified.

## Module status

| Module | Docs | Test evidence (2026-12-11) |
|---|---|---|
| 00 Foundation | [README](00_project_foundation/README.md) | `tests/common utils prompts config` 204 passed |
| 01 Orchestration | [README](01_orchestration/README.md) | 730 passed (32 live deselected) |
| 02 Plugin system | [README](02_plugin_system/README.md) | 408 passed; 62 manifests valid |
| 03 Device management | [README](03_device_management/README.md) | 109 backend + 489 device passed |
| 04 Communication | [README](04_communication/README.md) | 469 + 96 device channel + 5 NATS passed |
| 05 Memory and context | [README](05_memory_and_context/README.md) | 69 passed |
| 06 Executors | [README](06_executors/README.md) | covered by the 04 run |
| 07 Observability | [README](07_observability/README.md) | observability 53, causal 56, admin AI 27 passed; trace chain test isolated from the process-wide tracer 2026-12-15 (ISS-0353) |
| 08 Security | [README](08_security/README.md) | 153 passed, 2 skipped; admin-issued password reset codes [PAI-SEC-013](08_security/admin_password_reset.md) implemented 2026-12-16 (`tests/security` 214 passed); admin Audit log screen [PAI-SEC-014](08_security/admin_audit_log_screen.md) implemented 2026-12-17 (`tests/admin` + `tests/security` 505 passed); the audit log is durable (main database, 90-day retention, ISS-0010 closed) 2026-12-17 (`tests/admin` + `tests/security` + `tests/storage` 539 passed) |
| 09 API and server | [README](09_api_and_server/README.md) | 297 passed, 1 failed (missing `asyncpg` in venv); node 134 of 140 reported passed |
| 10 LLM, voice, media | [README](10_llm_and_voice/README.md) | 265 passed (fakes, no live providers) |
| 11 Agents and automation | [README](11_agents_and_automation/README.md) | 204 + 20 passed |
| 12 Built-in plugins | [README](12_builtin_plugins/README.md) | 111 passed, 4 skipped (`openpyxl`, `docx`, `PIL` missing in venv); layout standardisation [PAI-BIP-009](12_builtin_plugins/builtin_layout.md) implemented 2026-12-15 (one `plugin.py` + `handlers.py` per family, `textlist` merged into `dataops`, `builtin_manifest` and contract checks over built-ins with a shrink-only gaps list; ISS-0352 descriptions done for every family including `maps`/`web_search`, 21 untypable schemas recorded as reasoned manifest exceptions; explicit risk entries for every built-in at its derived level, known-gaps list empty); provider auto mode and failover [PAI-BIP-010](12_builtin_plugins/provider_auto_failover.md) implemented 2026-12-15, phases A to C (readiness of every maps / web search provider, `provider: auto` with `auto_order`, failure kinds, circuit breaker, admin probe; `tests/common/test_provider_chain.py`, `tests/maps`, `tests/websearch`, `tests/config/test_provider_auto_settings.py`, `tests/server/test_provider_admin_api.py`), phase D not started |
| 13 Frontend | [README](13_frontend/README.md) | 206 passed, 2 golden failures; `flutter analyze` 129 infos |

Per-feature design and implementation status is in [INDEX.md](INDEX.md). "Verified" appears only where the auditor ran the tests and named the result.

## Recently shipped (after the audit baseline)

| Feature | Doc | State | Not yet verified |
|---|---|---|---|
| Server notification feed: per-user history recorded from bus events (approvals, requests, devices, watches, agents, transfers, plugin failures), read state, `notification` frames; the app's bell reads it (404 = old on-device building); search and notifications open the exact task, approval, note, file or device; search hands "find files on my devices" to the Assistant | [PAI-COM-011](04_communication/notification_feed.md) | Implemented | Not run against a live stack or on a real phone |
| Pause / resume a file transfer (API, Python device, app; refused up front on a device that does not report `transfer.pause`) and the app's Send a file dialog with From (another device: typed path), To and Send | [PAI-COM-004](04_communication/file_transfer_relay.md) | Implemented | Not run against a live stack between two real devices (tests drive the broker, the Python device and the Dart handler with fakes); the dialog cannot list another device's folders, only its allowed roots |
| Device presence history: every online/offline change recorded, admin device dialog with details and History (#203) | [PAI-DEV-020](03_device_management/presence_history.md) | Implemented, merged | Retention is `devices.presence_retention_days` (90, one anchor event per device kept); offline time after a backend crash is stamped at the next start |
| Device resource reporting: CPU, memory, GPU, network, battery and PAI's own use on the heartbeat; owner switch `allow_resource_reporting` (on by default); 10-day configurable retention; admin Resources section (#204) | [PAI-DEV-021](03_device_management/resource_reporting.md) | Implemented for Linux/desktop/server agents; Android Dart side tested | **The Android Kotlin probe has not been compiled or run on a device**; the admin dialog was only rendered against mocked data |
| Shadow-mode resource scorer: records which device the reported figures would pick beside the router's pick; admin card on the Devices tab; routing unchanged (#208) | [PAI-ORCH-016](01_orchestration/resource_aware_routing.md) | Implemented, shipped as `orchestration.resource_routing: shadow` | No real decision data yet (needs two or more eligible devices); the card was rendered against a mocked API, not a live backend; real ranking (`on`) is deliberately not built |
| Code Review: resumable overnight model review of a codebase, dev-only admin tab + `pai-code-review` (PAI-OBS-008) | [code_review](07_observability/code_review.md) | Implemented, not yet merged | Not run over the whole codebase; tab not clicked through in a browser; Admin AI verifier needs the navigation tools of #236; recall of a small local model is partial (a live run found 5 of 6 planted bugs) |
| Admin Traces Overview: tool calls with input/output and status (denied, awaiting approval, timeout), model calls, memory, tasks per stage/replan, planner input; agent tool-call traces merged via `/system/traces/{id}/chain` | [PAI-OBS-009](07_observability/trace_overview.md) | Implemented, not yet merged | Checked on seeded traces in headless Chromium, not on a live stack's traces |
| Admin Alerts: seven fixed rules (device offline, provider failing, request failure rate, user near limit, database, device disk/memory, cloud server hours) checked every minute, firing/acknowledged/resolved with dedup and auto-resolve, history with retention, admin feed entries and live panel updates; Manage > Alerts in both looks | [PAI-OBS-010](07_observability/admin_alerts.md) | Implemented, not yet merged | Rules and routes unit-tested; view checked in headless Chromium on an isolated server with seeded alerts |
| Web chat status: stages and tool steps as one expandable log, `step` SSE events, final `failed` status when a request raises (#231) | [PAI-COM sse_streaming](04_communication/sse_streaming.md) | Implemented, merged | Not clicked through in a browser by me; the Flutter app does not show steps yet; the log is not saved with the message |
| Direct reply for an explicit `raw: false` after successful tools (#232) | [request_pipeline](01_orchestration/request_pipeline.md) | Implemented, merged | Shown as written when tools succeed: a per-capability opt-in is not built (TODO) |
| Device kinds for the planner: OFFLINE devices, kinds with none online, mobile/laptop wording, prompt `goal_decomposition` v1.3.4 (#233) | [task_graph_design](01_orchestration/dag_planner/task_graph_design.md) | Implemented, merged | No phone is registered on the dev backend: the "phone online" path is untested; chat-reply and agent prompts get no device list |
| Provider auto mode: readiness of every maps / web search provider, `provider: auto` with `auto_order` and failover on provider failures, circuit breaker, admin probe, Settings readiness badges, Resources Providers card; phase E: provider allowances counted per period, used-up providers skipped, `auto_strategy: weighted`, `exa` and `firecrawl` providers | [PAI-BIP-010](12_builtin_plugins/provider_auto_failover.md) | Implemented (phases A to C, E) | Never run against live providers (fakes only; tests make no real call); the admin views were not clicked through in a browser; circuits are per process |

Issues logged with this work: [ISS-0213 to ISS-0218](ISSUES.md).

Decision point for the scorer: after a week or two of data, read the card's "Free choice" figure first. If real choices between devices are rare, stop; otherwise review the disagreements before building manifest hints and ranking (exit criteria in PAI-ORCH-016 section 6).
Issue logged with this work: [ISS-0209](ISSUES.md) (duplicate test basename broke a single-process test run; fixed).

## UI redesign: two looks (2026-12-16)

Audit and direction in [PAI-FE-011](13_frontend/ui_redesign.md). The owner keeps both looks: the new calm "quiet" look (default) and the original HUD, picked by the server setting `appearance.look` (reloadable) for the app and the user web pages. Delivered in phases, one pull request each.

| Feature | Doc | State | Not yet verified |
|---|---|---|---|
| Look setting, `GET /appearance`, page stamping, theme per look, look-aware shared widgets, web quiet colours (phase 1) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Not run on a phone; HUD renders compared pixel-for-pixel with `main`, quiet only rendered in widget tests |
| Components, motion primitives, shell, Home, Assistant (phase 2) | [PAI-FE-011](13_frontend/ui_redesign.md) | Superseded by phase 2b | - |
| Mockup-matched tokens, line icons, building blocks, navigation (sidebar, rail, tab bar + More), Home, Assistant (phase 2b) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Not run on a phone; compared with the mockups in widget goldens only |
| Activity, task details, request timeline, approval dialog/sheet and the chat's inline approval, per-tab page stacks (phase 3) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Not run on a phone; compared with the mockups in widget goldens only |
| Devices, Terminal, Live log, Capabilities, Capability configuration, Plugin settings, Plugin test, Permissions (phase 4) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Not run on a phone; compared with the mockups in widget goldens only |
| Agents, Automations, Watches, Notes, Documents, Transfers, Settings, Help, Sign in, Voice, Test task, start-up (phase 5); empty/error/loading states and offline banner (phase 6) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Not run on a phone; compared with the mockups in widget goldens only |
| Every remaining app board: sign-in flow, search, notifications, dialogs, settings sub-pages, automation editor (phase 7a) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Not run on a phone; compared with the mockups in widget goldens only |
| User web pages: home, sign in / sign up, chat, approval dialog, "Reset your password" page (phase 7b) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Compared with the boards in headless Chromium only |
| Admin panel restyle (phase 8a: look stamped on the admin pages, `css/quiet.css` tokens, shell and shared classes, sign-in, reset, session expired, overview, Ask AI, confirm dialogs; the other views follow in 8b+) | [PAI-FE-011](13_frontend/ui_redesign.md) | Phase 8a implemented, in review; the remaining views planned | Compared with the boards in headless Chromium, light and dark at 1440x900; not checked on a phone width |
| Admin panel restyle, phase 8b (A2): Devices with the selected device beside the list, Users with AI use / cloud server columns and per-account limits, Usage & Cost, Resources, Wake words, Artifacts, Memory, the Terminal page (`css/quiet_devices.css`, `js/admin_quiet_model.js`) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Compared with the boards in headless Chromium at 1440x900, light and dark, on seeded demo data (no live usage ledger, no managed servers); not checked on a phone width |
| Admin panel restyle, phase 8c (A3): Plugins with tiles, the plugin page (About, Users with Enable/Disable for built-ins, Devices), Plugin Lab as a right-hand sheet, LLM Test, Playground, Code Review and Settings in the quiet look (`css/quiet_plugins.css`) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Compared with the boards in headless Chromium, light and dark at 1440x900; not checked on a phone width; the board's "Enabled for new users" / "Ask before each use" switches have no backend |
| Admin Observe views in the quiet look (phase 8b A1: Traces list + trace page, Graph, Live DAGs, Events, Raw JSON, Tasks, Active Tasks; trace list LLM calls count) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented, in review | Compared with the boards in headless Chromium, light and dark at 1440x900; not checked on a phone width |
| Admin panel at phone and tablet width in the quiet look (phase 8d: page heads wrap, phone table cards, trace page stacks; ISS-0374) | [PAI-FE-011](13_frontend/ui_redesign.md) | Implemented | Checked in headless Chromium at 390x844 and 768x1024, light only; not on a real phone |

## Home and command-center work (2026-12-13)

From the product note `ui.md`; design, audit and task list in [PAI-FE-008](13_frontend/home_command_center.md), one branch and pull request per task, each checked by the full local parallel test run (last runs: 5709 passed, 0 failed with backend and frontend; 1254 frontend only). Merged: the tab enum and renames, Home and its sections, the Devices tab, request steps on the task page, the Activity tab, Capabilities grouped by outcome, the landing-page copy, the starter gallery and the two API additions (`GET /devices/{id}/resources/latest`, `step_id`/`stage` on tasks, `status` on `/account/devices`). Open at the time of writing: saved prompts (backend #340, app #341), fill-in blanks (#342) and the web chat parity (#343).

| Feature | Doc | State | Not yet verified |
|---|---|---|---|
| Home, Devices, Activity, Capabilities, starter gallery, request steps | [PAI-FE-008](13_frontend/home_command_center.md) | Implemented, merged | Not run on a phone; goldens skipped locally and in CI; no `flutter analyze` run for infos |
| Saved prompts | PAI-API-007 (in PR #340) | Implemented, in review | mypy not run on the backend changes |
| Saved prompts with blanks | PAI-FE-009 (in PR #342) | Implemented, in review | Not run on a phone |
| Web chat parity | [PAI-FE-008](13_frontend/home_command_center.md) | Implemented, in review | Rendered once in headless Chromium against stubbed answers; not used signed in against a real server |

Issues logged with this work: [ISS-0279 to ISS-0283](ISSUES.md). Getting these screens onto a phone needs a signed Android release (ISS-0283).

## Planning-engine roadmap (2026-12-12): reliability, recovery, replanning

Built from the architecture assessment of the planning engine (plan, run, verify, recover, replan), one pull request per item, each checked by the full parallel test run (about 4,200 tests, 0 failed). Everything that changes behaviour in a risky way is OFF by default.

| Feature | Doc | State | Not yet verified |
|---|---|---|---|
| Code-side planner fixes (repeat guard, file hint, JSON note, route summary) | [plan_tiers_live 7b](01_orchestration/dag_planner/plan_tiers_live.md) | Implemented (2026-12-15) | No measurable live gain on qwen3.7-flash (34/64 vs 39/64, noise); repeat guard not measured live; several-results-into-one-text open (ISS-0327) |
| Correctness fixes: stage-two task keys, cancel on timeout, fail on disconnect, atomic idempotent create, stale-write guard, `ServerExecutor` retries, dead code removed, parameter validation, duplicate ids, overlapping runs (ISS-0226 to ISS-0234) | [task_lifecycle](01_orchestration/execution_engine/task_lifecycle.md), [device_executor_protocol](06_executors/device_executor_protocol.md) | Merged | Against a live device fleet |
| Failure classification (class, recovery action, `may_have_run`, backoff, jitter) | [PAI-ORCH-019](01_orchestration/execution_engine/failure_classification.md) | Merged | Message heuristics on real device errors |
| Plan persistence, interrupted-plan sweep, `GET /plans`, resume (`POST /plans/{id}/resume`) | [PAI-ORCH-020](01_orchestration/execution_engine/plan_persistence.md) | Merged | A real restart under load |
| Ordering of parallel steps that touch the same file (`orchestration.resource_locks`, ON by default since 2026-12-15) | [PAI-ORCH-026](01_orchestration/dag_planner/resource_locking.md) | Merged (default on, ISS-0330) | Cross-request locking and `$ref`-derived paths not covered; Android `files` relies on the code table |
| Planner safety checks moved from the prompt into code: invented copy/move destinations and overwrite targets ask (ASK-06), `askIfUnspecified` parameters ask instead of taking the default (ASK-02), a named device kind with none online asks for any goal (DEV-03/DEV-05) | [PAI-ORCH-017](01_orchestration/dag_planner/plan_checks.md) | Implemented (ISS-0331, ISS-0332, ISS-0333) | Prompt rules not removed yet (later prompt-shrink batch); only Android `camera.capture` `lens` is marked |
| Per-attempt output records, `GET /tasks/{id}/attempts` | [PAI-ORCH-008](01_orchestration/execution_engine/execution_records_and_provenance.md) | Merged (reading outputs back by `$ref` across stages not built) | |
| Manifest `postconditions` / `sideEffects`, `verification_failed`, irreversible-retry gate | [PAI-ORCH-021](01_orchestration/execution_engine/task_verification.md) | Merged | No shipped plugin declares them yet |
| Replan after a failure (`orchestrator.replan_on_failure`, OFF), prompt v1.3.7, lessons from a replan | [PAI-ORCH-022](01_orchestration/dag_planner/replan_on_failure.md), [plan_lessons](05_memory_and_context/plan_lessons.md) | Merged, off by default | Validated live on one model (5 of 5 scenarios, see the doc); other models and more samples |
| Admin Memory tab (dev tools only): every memory layer per account, recall log with the prompt text each recall produced | [PAI-MEM-010](05_memory_and_context/memory_inspector.md) | Implemented | The recall log is in RAM only; checked in headless Chrome (not in the Flutter app, which has no such tab) |
| Per-device concurrency cap, device re-selection after a lost device, recovery waits for the device to reconnect | [device_executor_protocol](06_executors/device_executor_protocol.md), [failure_classification](01_orchestration/execution_engine/failure_classification.md) | Merged | |
| `resource_routing: on` and manifest `needsGpu` (shipped config now `on`; `shadow` is the rollback) | [PAI-ORCH-016](01_orchestration/resource_aware_routing.md) | Built; owner decision to enable | The shadow data that PAI-ORCH-016 section 6 asks for |
| Native plugin C ABI v2 (typed JSON, blobs; v1 dropped), 7 native plugins re-released on it | [PAI-PLG-016](02_plugin_system/native_abi_v2.md) | Merged when the PR lands | Android Kotlin/Gradle/NDK part and the Dart change not built or run; `camera.stream` success path not run on a camera; the app does not yet move blobs by itself (transfer service) |
| Tooling: `scripts/run_tests_parallel.py` (backend suite in about 220 s; also runs the Flutter suite and picks the side(s) from the git diff), `pytest-xdist` | `CLAUDE.md` | Merged | |

Deliberately NOT built: receding-horizon (MPC-style) planning, HTN method libraries, automatic resume at startup (a step with an unknown outcome must not re-run unattended), a unique database column for the idempotency key (needs a migration decision), a heartbeat lease for a task running on a device that stays connected but silent (the call's own timeout covers it). The decision points and reasons are in the design docs' "Known limitations".
Measured live and decided (2026-12-12, Qwen3-32B-AWQ): staged planning stays OFF by default (0 of 3 discovery goals needed it: the planner chains `files.list(sort, limit)` into `files.read` through a `$ref` in one plan; 0 of 3 specified goals used it) and a separate receding-horizon mechanism is not built (references already resolve BEFORE a step reaches the approval dialog, so the user approves real observed values: the safe-portion-first loop exists). Deliberately NOT built: HTN method libraries, automatic resume at startup (a step with an unknown outcome must not re-run unattended), a unique database column for the idempotency key (needs a migration decision), `$ref` across staged-planning stages, milestones in the staged output, a heartbeat lease for a task running on a device that stays connected but silent (the call's own timeout covers it). The decision points and reasons are in the design docs' "Known limitations".
Deliberately NOT built: receding-horizon (MPC-style) planning, HTN method libraries, automatic resume at startup (a step with an unknown outcome must not re-run unattended), `$ref` across staged-planning stages, milestones in the staged output, a heartbeat lease for a task running on a device that stays connected but silent (the call's own timeout covers it). The decision points and reasons are in the design docs' "Known limitations".

## Not started (designs exist)
Data-dependent plans ([PAI-ORCH-034](01_orchestration/dag_planner/data_dependent_plans.md), approved 2026-12-15; phase 1 built 2026-12-15: `data.select`, `text.format`, structured `docker.ps` / `files.list` items, prompt v1.3.15; phase 3 built 2026-12-15: under the `staged` strategy a file choice or result text is found by one read-only stage before the user is asked; phase 4 built 2026-12-15: prompt v1.3.16 drops duplicate and code-enforced rules and renders family rules (files, transfer, notes, maps, agent ...) only for the capability families shown, a first plan 5,884 -> 4,003 tokens with every family; prompt v1.3.18 rewrites the always-shown core one rule per sentence (every family 3,389 tokens, a narrowed calc or maps plan about 1,850-1,960) with two more rules in code (a tool step waiting for the reply is refused, a `<...>` fill-in path is asked for), live dev tiers on the local model level with v1.3.17; the whole-plan constrained schema is built behind `orchestrator.constrain_plan_output` and left off (no gain measured); phase 5 built 2026-12-15: one contract per shared capability id (`plugin_registry/contracts/`), a manifest `unsupported` list (schemaVersion 4) the device agent and the app refuse with `unsupported_parameter`, a registry test against the contracts (known gaps 29 ids / 259 at the start -> 0: the last one, `computer.long_press` `method` on Linux, closed by computer_control 1.0.6), native C++ and Android rebuilds (files 1.2.8, camera 1.0.10, desktop 1.2.5, shell 1.0.4, phone 1.0.4, computer_control 1.0.5 Android and 1.0.6 Linux; Android verified by JVM tests, not on a device), structured lists for docker.stats / system.disk / process.list / git.log / git.branch / files.du, a description floor (42 -> 0 short capability descriptions, 110 -> 0 undescribed parameters after `browser_linux` 1.0.9, ISS-0346; desktop's in-folder tests ported to `plugin_registry/tests/plugins/desktop`, ISS-0347) and overlap decisions; phase 2 built 2026-12-15: `foreach` fan-out phase A ([PAI-ORCH-006](01_orchestration/dag_planner/foreach_fan_out.md)) behind `orchestration.task_foreach` (default off): a read-only step that never asks runs once per item of an earlier list, at most `security.authorization.foreach_max_items` (20) items, 4 at a time, 2 fan-outs per plan; failed items reported as gaps; later steps read every result with `"aggregate": "collect"`; prompt v1.3.17); attempt ids and the read-back of stored outputs ([PAI-ORCH-008](01_orchestration/execution_engine/execution_records_and_provenance.md)); large value spilling ([PAI-ORCH-009](01_orchestration/execution_engine/large_value_spilling.md)). Conditional edges deferred. Goal checks ([PAI-ORCH-035](01_orchestration/dag_planner/goal_checks.md), approved 2026-12-15; phases A and B built 2026-12-15): after the last stage every step's result is checked against its declared contract in code (`orchestration/outcome_check.py`, on by default: 0 bytes written or `ok: false` = not done, an empty result = "nothing found", `goal_met` on `plan.completed`, `chat.reply` v1.8.0 GOAL CHECK block, unchanged prompt when nothing is unmet); "try again" (`orchestration/retry_request.py`, behind `orchestration.retry_without_replan`, off by default) reruns the same single-stage plan through the resume machinery as version N+1 `kind: retry` when the failure was not the plan's fault (completed steps reused, never re-sent; fresh request id, nothing pre-approved), plans again when it was, and after a denial or an unsafe timeout only explains until the user says yes. Not started: the requirement checklist (phase C) and the model judge (phase D).

## Highest-severity findings (16 High, 60 Medium, 122 Low in ISSUES.md after the deep audit)
- ISS-0028 `browser_linux` manifest parameter names do not match the plugin code (end-to-end not run).
- ISS-0056 trace error text is stored unredacted (secrets in exception messages reach traces, the causal graph and admin AI).
- ISS-0077 watch-pattern ReDoS on the device (planner-supplied patterns, no approval).
- ISS-0078 agent calls to ask-first built-ins may skip the confirmation dialog (needs end-to-end verification).
- ISS-0098 admin escalation: registration is case-sensitive, admin e-mail match is not (reproduced).
- ISS-0031 cross-user write via `/plugins/device/{id}/reconcile` (reproduced).
- ISS-0015 device tokens never revoked and refresh after device and owner are deleted (reproduced).
- ISS-0097 login JWT in WebSocket URLs reaches access logs when started with `uvicorn --factory`.
- New: `X-PAI-Device-Id` with a login token bypasses the per-device remote-access switches; `memories.key` is globally UNIQUE; usage limit is a pre-check (concurrent calls overshoot); `git_server`/`shell_server` run repository-config commands. Full list: ISSUES.md, [PAI-SEC-010](08_security/authorization_matrix_results.md), [PAI-SEC-011](08_security/security_code_sweep.md).
- ISS-0106 unauthenticated `WS /devices/ws/translate` and `/ws/permissions` (unbounded buffer; no callers).
Medium themes: logins are never re-checked against the DB (7-day tokens survive user deletion), no login rate limit, in-memory audit log, unwired `PluginGuard`, network scope always denies, `ServerExecutor` never runs its handlers, control-frame keys mismatch between app and backend, voice STT/TTS outside usage limits.
Also many CLAUDE.md statements are stale (see ISS rows typed `mismatch`/`doc`).

## Major outstanding work
1. Triage and fix the 16 High issues (separate code changes; the owner decides).
2. Build the three Proposed orchestration designs (`TODO.md` "Task data flow").
3. Owner decision for [ADR-0004](99_architecture_decisions/ADR-0004-fan-out-security-settings.md).
4. Review the three judgement-call placements from the 2026-12-11 `docs/` move (ISS-0122, camera plan, routines plan). (CLAUDE.md was corrected on 2026-12-11 for the contradictions found; the code-side fixes remain open in ISSUES.md.)
5. Second-pass audits of the areas each README lists as not audited (e.g. Kotlin/native Android code, line-level scheduler logic, PostgreSQL behaviour, live providers).

## Change history
| Date | Change |
|---|---|
| 2026-12-17 | Admin Alerts (PAI-OBS-010): `AlertService` checks seven fixed rules over existing signals every minute (no model), keeps alerts in the `alerts` table, notifies admins through the feed and the admin event stream; `/admin/alerts` routes and the Manage > Alerts view (ISS-0369) |
| 2026-12-17 | Every LLM provider reads its own key variable (`LLM_PROVIDERS__<ID>__API_KEY`); the shared `LLM_PROVIDER__API_KEY` is a warned fallback for `airouter` and old `llm_provider` blocks only; ISS-0368 |
| 2026-12-16 | Several LLM providers and every model call on a named route (PAI-LLM-011): `llm_providers` (id -> connection, key from a named .env variable), `llm_routes` for all 17 catalogue routes incl. 7 planner steps, router keyed by provider id, Settings editors, `GET /system/llm/catalog`; ISS-0361 |
| 2026-12-15 | Admin Traces Overview (PAI-OBS-009): one tab with tool calls (input/output/status), model calls, memory reads/writes, tasks per planning round and planner input; linked agent traces through `GET /system/traces/{id}/chain` |
| 2026-12-14 | Reasoning levels per role (PAI-LLM-010): `llm_reasoning` none/minimal/low/medium/high, planner `low` and chat `none` by default, works on gateways and local servers, Settings dropdowns; ISS-0295 |
| 2026-12-14 | File path resolution designed (PAI-PLG-015, proposed, no code): folder names and aliases (Downloads, Documents, root) to absolute device paths; ISS-0292 |
| 2026-12-14 | File path resolution steps 7 and 8: a plain message for every path problem code; `transfer.send`, `watch.create` and log channels place folder names on their device (PAI-PLG-015) |
| 2026-12-14 | File path resolution step 11: device ladder for steps about files (named, requesting device, only candidate, otherwise ask) and a requester-first tie-break in `DeviceSelector` (PAI-PLG-015) |
| 2026-12-12 | Planning-engine roadmap recorded (failure classification, plan persistence and resume, verification, replanning, device cap and re-selection, resource routing `on`); what is not built and why |
| 2026-12-11 | Device presence history now pruned (`devices.presence_retention_days`, 90, anchor event kept); web Settings page has the resource-sharing switch |
| 2026-12-11 | Recorded the three device features built after the audit (presence history, resource reporting, shadow routing scorer) with their unverified parts; counts updated (149 documents, 139 ids, 210 issues) |
| 2026-12-11 | Plugin Lab 1.1: real planner filter (`only_capabilities`), live run progress and cancel, why-did-this-fail link, saved LLM test cases (PAI-PLG-014) |
| 2026-12-11 | Admin Plugin Lab (PAI-PLG-014) added: dev-only manifest viewer, manual capability test and LLM test in the admin Plugins tab (`admin.dev_tools` + development environment) |
| 2026-12-11 | Feature docs added: trace_diagnostics (PAI-OBS-007) and plan_checks (PAI-ORCH-017); files_server 1.1.4 and the file-parameter hint (#209, ISS-0210) recorded |
| 2026-12-11 | Trace 194f5523 work recorded: envelope fix for file handles, plan checks, tool-result capture mode, repeated-value warning, failure attribution and code references for admin_ai (ISS-0199 to ISS-0208; source changes uncommitted) |
| 2026-12-11 | Engineering docs moved from `docs/` into `design_docs/` ([ADR-0005](99_architecture_decisions/ADR-0005-engineering-designs-live-in-design-docs.md)) |
| 2026-12-11 | Deep audit (second pass, 6 areas, authorization matrix of 240 routes); coverage register added |
| 2026-12-11 | Initial status; all modules audited |

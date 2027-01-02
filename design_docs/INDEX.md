# PAI Engineering Design Index

> Central directory of all engineering design documentation. Update this index whenever a document is created, renamed, moved, or deprecated.
> Last audit pass: 2026-12-11 (all 14 modules; depth and gaps are stated in each module README under "not audited").

## Project overview
- [System Architecture](ARCHITECTURE.md) (PAI-ARCH-001)
- [Project Status](PROJECT_STATUS.md) (PAI-STATUS-001)
- [Issues found during audits](ISSUES.md) (PAI-ISSUES-001)
- [Coverage register: every package, plugin and folder mapped to its design docs](COVERAGE.md) (PAI-COV-001)
- [Documentation rules](README.md) · [Feature template](TEMPLATE.md) · [ADR template](99_architecture_decisions/ADR_TEMPLATE.md)
- [Project foundation](00_project_foundation/README.md)

## Modules

| # | Module | README | Audit status | Updated |
|---|---|---|---|---|
| 00 | Project foundation | [README](00_project_foundation/README.md) | **Audited** | 2026-12-11 |
| 01 | Orchestration | [README](01_orchestration/README.md) | **Audited** | 2026-12-11 |
| 02 | Plugin system | [README](02_plugin_system/README.md) | **Audited** (native, Kotlin and in-tree plugin suites not run) | 2026-12-11 |
| 03 | Device management | [README](03_device_management/README.md) | **Audited** (terminal, watch, transfer, channels, indexer not yet) | 2026-12-11 |
| 04 | Communication | [README](04_communication/README.md) | **Audited** | 2026-12-11 |
| 05 | Memory and context | [README](05_memory_and_context/README.md) | **Audited** | 2026-12-11 |
| 06 | Executors | [README](06_executors/README.md) | **Audited** | 2026-12-11 |
| 07 | Observability | [README](07_observability/README.md) | **Audited** | 2026-12-11 |
| 08 | Security | [README](08_security/README.md) | **Audited** | 2026-12-11 |
| 09 | API and server | [README](09_api_and_server/README.md) | **Audited** | 2026-12-11 |
| 10 | LLM, voice and media | [README](10_llm_and_voice/README.md) | **Audited** | 2026-12-11 |
| 11 | Agents and automation | [README](11_agents_and_automation/README.md) | **Audited** | 2026-12-11 |
| 12 | Built-in plugin families | [README](12_builtin_plugins/README.md) | **Audited** | 2026-12-11 |
| 13 | Frontend | [README](13_frontend/README.md) | **Audited** | 2026-12-11 |

## Feature design documents
(generated from each document's header table by `regen_index.py` logic; module READMEs are in the table above)

### 00 Project Foundation
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-FND-001 | [Configuration system](00_project_foundation/configuration_system.md) | Approved | Implemented |
| PAI-FND-002 | [Prompt registry and prompt versions](00_project_foundation/prompt_registry_and_versions.md) | Approved | Implemented |
| PAI-FND-003 | [Lifecycle protocol and the Manager pattern](00_project_foundation/lifecycle_and_manager_pattern.md) | Approved | Implemented |
| PAI-FND-004 | [Versioning and release tooling](00_project_foundation/versioning_and_release_tooling.md) | Approved | Implemented |
| PAI-FND-005 | [Project layout, entry points, CI and shared utilities](00_project_foundation/project_layout_and_tooling.md) | Approved | Implemented |
| PAI-FND-006 | [PAI capability map: status and TODO](00_project_foundation/capability_map_status.md) | Snapshot | Not re-audited |
| PAI-FND-007 | [Issue verification by reproduction (2026-12-11)](00_project_foundation/issue_verification_2026_12_11.md) | Approved | Verified |
| PAI-FND-008 | [Coding standards and their enforcement](00_project_foundation/coding_standards_and_enforcement.md) | Approved | Implemented |
| PAI-FND-009 | [pai-prompts: prompt registry as a standalone package](00_project_foundation/pai_prompts_package.md) | Approved | Implemented |

### 01 Orchestration
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-ORCH-001 | [Request Pipeline (TaskOrchestrator)](01_orchestration/request_pipeline.md) | Approved | Implemented |
| PAI-ORCH-002 | [Capability Routing](01_orchestration/capability_routing.md) | Approved | Implemented |
| PAI-ORCH-003 | [Task Graph Design (planning)](01_orchestration/dag_planner/task_graph_design.md) | Approved | Implemented |
| PAI-ORCH-004 | [Dependency Resolution and DAG Execution](01_orchestration/dag_planner/dependency_resolution.md) | Approved | Implemented |
| PAI-ORCH-005 | [Task Output Transfer (task references)](01_orchestration/dag_planner/task_output_transfer.md) | Approved | Implemented, `orchestration.task_references` on by default since 2027-01-02 |
| PAI-ORCH-006 | [Fan-out and Aggregation (`foreach`)](01_orchestration/dag_planner/foreach_fan_out.md) | Phase A approved; B to D proposed | Phase A built behind `orchestration.task_foreach` (read-only steps that never ask, `collect`, caps, gaps reported, taint passed on); B to D not started |
| PAI-ORCH-007 | [Task Lifecycle (TaskManager)](01_orchestration/execution_engine/task_lifecycle.md) | Approved | Implemented |
| PAI-ORCH-008 | [Execution Records and Provenance](01_orchestration/execution_engine/execution_records_and_provenance.md) | Proposed | **Partly implemented** (attempt records and the attempt number on spans; provenance rows not built) |
| PAI-ORCH-009 | [Large Value Spilling](01_orchestration/execution_engine/large_value_spilling.md) | Approved | **Implemented** (2027-01-02, for texts up to 256 KiB) |
| PAI-ORCH-010 | [Scheduled Actions](01_orchestration/task_scheduler/scheduled_actions.md) | Approved | Implemented |
| PAI-ORCH-011 | [Task-to-task references (long-form design)](01_orchestration/dag_planner/task_references_design.md) | Approved for phases 0 to 3 and the `*` projection; `foreach` step A approved | Implemented behind `orchestrator.task_references`; `foreach` step A built (section 33); sections 1 to 31 restored (ISS-0342) |
| PAI-ORCH-012 | [Typed Dataflow and Artifact Management System (proposal)](01_orchestration/dag_planner/typed_dataflow_proposal.md) | Partially accepted | Only the accepted parts are planned |
| PAI-ORCH-013 | [Shell-style script planner (future work)](01_orchestration/dag_planner/shell_script_planner_design.md) | Superseded by PAI-ORCH-042 | Not Started |
| PAI-ORCH-014 | [Orchestration Test Traceability](01_orchestration/test_traceability.md) | Approved | n/a |
| PAI-ORCH-015 | [Deep Audit 2026-12-11: Orchestration Findings](01_orchestration/deep_audit_findings.md) | Approved | n/a |
| PAI-ORCH-017 | [Deterministic Plan Checks](01_orchestration/dag_planner/plan_checks.md) | Approved | Implemented |
| PAI-ORCH-018 | [Staged Planning](01_orchestration/dag_planner/staged_planning.md) | Approved | Implemented, used where `auto` picks it (the default since 2027-01-02) |
| PAI-ORCH-031 | [Planning Strategies](01_orchestration/dag_planner/planning_strategies.md) | Approved | Phases 1 to 4 implemented (interface, `single_shot` and `staged` wrappers, setting, live reload, tier comparison, `hierarchical`, `auto`) |
| PAI-ORCH-019 | [Failure Classification](01_orchestration/execution_engine/failure_classification.md) | Approved | Implemented (classification, retry decision, backoff; other recovery actions recorded only) |
| PAI-ORCH-020 | [Plan Persistence](01_orchestration/execution_engine/plan_persistence.md) | Approved | Implemented (record, interrupted sweep, read API) |
| PAI-ORCH-032 | [Invented Capability Ids](01_orchestration/dag_planner/invented_capability_ids.md) | Approved | Implemented (constraint flag off) |
| PAI-ORCH-033 | [Graded Live Planner Tiers](01_orchestration/dag_planner/plan_tiers_live.md) | Approved | Implemented (live model, baseline v1.3.11; first fix round v1.3.14; held-out split and paraphrases) |
| PAI-ORCH-034 | [Data-Dependent Plans](01_orchestration/dag_planner/data_dependent_plans.md) | Approved | Phases 1 and 3 built (`data.select`, `text.format`, structured `docker.ps` / `files.list` items, prompt v1.3.15; one read-only stage before asking); phase 5 built (contract files, manifest `unsupported`, registry test against the contracts, native and Android rebuilds, description floor, overlap decisions; no known gap left, the last closed by computer_control 1.0.6 Linux, ISS-0339); phase 4 built (prompt v1.3.16: duplicates and code-enforced rules cut, family rules per shown family; prompt v1.3.18: core rewrite, two more rules in code; whole-plan schema behind `orchestrator.constrain_plan_output`, off, no measured gain); phase 2 built (`foreach` phase A, `collect`, prompt v1.3.17) |
| PAI-ORCH-036 | [Speculative Planning](01_orchestration/speculative_planning.md) | Approved | Implemented 2026-12-20 (`orchestration.speculative_planning`, on by default) |
| PAI-ORCH-037 | [Splitting TaskOrchestrator](01_orchestration/orchestrator_split.md) | Approved | Done 2026-12-23, 7 steps (resume, auto-resume, "try again", the reply, the outcome check, replanning, plan records and memory in their own modules) |
| PAI-ORCH-038 | [Explore, Then Act](01_orchestration/dag_planner/explore_then_act.md) | Approved | **Partial** |
| PAI-ORCH-039 | [Intelligent Executor](01_orchestration/execution_engine/intelligent_executor.md) | Draft | **In Progress** (phases 0 to 2 done, step repair off) |
| PAI-ORCH-040 | [From Planner to Assistant](01_orchestration/assistant_direction.md) | Draft | **In Progress** (step repair and situation awareness built, both off) |
| PAI-ORCH-041 | [Tool Search](01_orchestration/dag_planner/tool_search.md) | Draft | **Not Started** |
| PAI-ORCH-042 | [Script Plans](01_orchestration/dag_planner/script_plans.md) | Draft | **In Progress** (P1 to P9 built; the default since 2027-01-02, P10 open) |
| PAI-ORCH-043 | [Script Language and Interpreter](01_orchestration/dag_planner/script_language.md) | Draft | **Implemented** (P1; nothing uses it yet) |
| PAI-ORCH-044 | [Script Compiler](01_orchestration/dag_planner/script_compiler.md) | Draft | **In Progress** (P2 and P3 built: straight scripts run end to end with `orchestration.plan_language: script`, the default since 2027-01-02; P4 built: conditions, `try`, loops that read; P6 built: going on after a failed step, `more(...)`, looking first, worded steps of skills) |
| PAI-ORCH-045 | [Script Approvals, Schedules and `this_device`](01_orchestration/dag_planner/script_approvals_and_schedules.md) | Draft | **Complete** (one question for reading, one for several steps, loops that change something and names from a result in bound actions built, `orchestration.script_group_approvals` default off, `script_changing_loops` default on; a scheduled function with one fixed call built; whole scripts on a schedule built, `orchestration.script_schedules`, default on, with their screens in the app; `this_device` built) |
| PAI-ORCH-046 | [Scripts and the Assistant Stages; Removal](01_orchestration/dag_planner/script_takeover.md) | Draft | **In Progress** (P0 and P9: both languages compared by what is done in the end, switch for the fallback, scripts are the default by the owner's decision; P10 later) |
| PAI-ORCH-047 | [Working With Data of Any Size](01_orchestration/large_data.md) | Approved | **In Progress** (steps 1 to 3 and part 1 of step 4 built: big files are read as far as was promised, the limit for the model follows its speed, nothing is cut in silence, files without a place go to Documents, servers search files of any size and count what is alike, texts up to 256 KiB between steps, summaries in parts; PAI's own lists and connected services say when they are not everything; device plugins open) |
| PAI-ORCH-035 | [Goal Checks](01_orchestration/dag_planner/goal_checks.md) | Approved | Phases A and B built 2026-12-15: outcome check after the last stage (code evidence, `goal_met`, `chat.reply` v1.8.0, on by default) and "try again" reruns the same plan through resume (`orchestration.retry_without_replan`, off by default); phases C (requirement checklist), D (outcome judge) and a model plan check wired 2026-12-20 behind `orchestration.requirement_checklist` / `outcome_check_judge` / `plan_check_llm` (all off by default, reloadable) |
| PAI-ORCH-030 | [Plan-Level Scenario Tests](01_orchestration/dag_planner/plan_scenarios_live.md) | Approved | Implemented (live model) |
| PAI-ORCH-022 | [Replanning After a Failure](01_orchestration/dag_planner/replan_on_failure.md) | Approved | Implemented, on by default since 2027-01-02 |
| PAI-ORCH-024 | [Cancelling a Whole Request](01_orchestration/dag_planner/cancel_request.md) | Approved | Implemented |
| PAI-ORCH-025 | [Durable State](01_orchestration/execution_engine/durable_state.md) | Proposed | **Partly implemented** (5.1 event log profile, 5.2 artifacts, 5.3 auto-resume built; restart reconciler not started) |
| PAI-ORCH-026 | [Resource Locking Between Parallel Steps](01_orchestration/dag_planner/resource_locking.md) | Approved | Implemented (flag off; plugin manifests and prompt note pending) |
| PAI-ORCH-023 | [Skills](01_orchestration/skills.md) | Accepted | Phase 1 built 2026-12-22 (procedures, `/skills`, `/run`, app list, run form and live checklist; off by default); phase 2 built 2026-12-23: PAI writes a skill on request, the app editor, "Save as skill", start phrases, checkpoints; phase 3 built 2026-12-23: guides, "which skill fits?", own copies; phase 4 built 2026-12-23: schedules, failure counts, admin page, web list |
| PAI-ORCH-021 | [Task Verification](01_orchestration/execution_engine/task_verification.md) | Approved | Implemented (manifest postconditions, `sideEffects`, irreversible-retry gate) |
| PAI-ORCH-016 | [Resource-Aware Routing (shadow-mode scorer)](01_orchestration/resource_aware_routing.md) | Approved | Shadow only (routing unchanged) |

### 02 Plugin System
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-PLG-001 | [Plugin Architecture](02_plugin_system/plugin_architecture.md) | Approved | Implemented |
| PAI-PLG-002 | [Capability Discovery](02_plugin_system/capability_discovery.md) | Approved | Implemented |
| PAI-PLG-003 | [Plugin Lifecycle](02_plugin_system/plugin_lifecycle.md) | Approved | Partially Implemented |
| PAI-PLG-004 | [Manifest and Schema](02_plugin_system/manifest_and_schema.md) | Approved | Verified |
| PAI-PLG-005 | [Plugin Versioning and Release](02_plugin_system/plugin_versioning_and_release.md) | Approved | Partially Implemented |
| PAI-PLG-006 | [Remote Install Operations](02_plugin_system/remote_install_operations.md) | Approved | Implemented |
| PAI-PLG-007 | [Device Plugin State: Reconcile, Permission Reports, Per-Device Settings](02_plugin_system/device_plugin_state.md) | Approved | Implemented |
| PAI-PLG-008 | [Plugin Catalogue](02_plugin_system/plugin_catalogue.md) | Approved | Implemented |
| PAI-PLG-009 | [Files Plugins (files, files_android, files_server)](02_plugin_system/files_plugins.md) | Approved | Implemented |
| PAI-PLG-010 | [Shell Plugins (shell, shell_server)](02_plugin_system/shell_plugins.md) | Approved | Partially Implemented |
| PAI-PLG-011 | [Browser Plugin (browser_linux)](02_plugin_system/browser_plugin.md) | Approved | Partially Implemented |
| PAI-PLG-012 | [Computer Control Plugin (computer_control_linux, computer_control_android)](02_plugin_system/computer_control_plugin.md) | Approved | Implemented |
| PAI-PLG-013 | [Server-Device Plugins: Adversarial Test Results (2026-12-11)](02_plugin_system/server_plugin_adversarial_tests.md) | Audit record | Verified |
| PAI-PLG-014 | [Admin Plugin Lab (dev-only plugin inspector and tester)](02_plugin_system/admin_plugin_lab.md) | Approved | Implemented |
| PAI-PLG-015 | [File path resolution (folder names and aliases to device paths)](02_plugin_system/file_path_resolution.md) | Proposed | Partially Implemented |
| PAI-PLG-016 | [Native plugin C ABI v2 (typed JSON, binary blobs, v1 dropped)](02_plugin_system/native_abi_v2.md) | Approved | Partially Implemented |
| PAI-PLG-017 | [Admin plugin policies ("Enabled for new users", "Ask before each use")](02_plugin_system/admin_plugin_policies.md) | Implemented | Implemented |
| PAI-PLG-018 | [Linux location and device info plugins](02_plugin_system/linux_location_device_info.md) | Implemented | Implemented |
| PAI-PLG-019 | [Integrations over MCP](02_plugin_system/integrations_mcp.md) | Approved | Phase 1 built (a check with a real GitHub token is left); phase 2 built (Notion, Canva, Hugging Face accounts, Connect button in chat) and phase 3 built (Google Calendar, Gmail, Drive); phase 4 built (sending, sharing, deleting, comments, a service's own questions), phase 5 (YouTube, servers users add) built; phase 6 (Outlook, OneDrive, Teams) built; a check with real accounts is left |

### 03 Device Management
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-DEV-001 | [Device Architecture](03_device_management/device_architecture.md) | Approved | Implemented |
| PAI-DEV-002 | [Device Registration](03_device_management/device_registration.md) | Approved | Implemented |
| PAI-DEV-003 | [Remote Execution](03_device_management/remote_execution.md) | Approved | Partially Implemented |
| PAI-DEV-004 | [Device Enrollment and Credentials](03_device_management/device_enrollment_and_credentials.md) | Approved | Verified |
| PAI-DEV-005 | [Remote Access Switches](03_device_management/remote_access_switches.md) | Approved | Verified for storage, push and the device-side re-check |
| PAI-DEV-006 | [Device Agent Package (`pai-device`)](03_device_management/device_agent_package.md) | Approved | Implemented |
| PAI-DEV-007 | [Managed Cloud Server](03_device_management/managed_cloud_server.md) | Approved | Verified at unit and API level with fakes |
| PAI-DEV-008 | [Device and Backend Updates](03_device_management/device_updates.md) | Approved | Implemented |
| PAI-DEV-009 | [Device Crash Reports](03_device_management/crash_reports.md) | Approved | Implemented |
| PAI-DEV-020 | [Device Presence History](03_device_management/presence_history.md) | Approved | Implemented |
| PAI-DEV-021 | [Device Resource Reporting](03_device_management/resource_reporting.md) | Approved | Implemented (Android Kotlin not built) |
| PAI-DEV-010 | [Device Agent Deep Audit (2026-12-11)](03_device_management/device_agent_deep_audit.md) | Audit record | Verified for the behaviours listed with a repro |

### 04 Communication
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-COM-001 | [WebSocket Architecture](04_communication/websocket_architecture.md) | Approved | Implemented |
| PAI-COM-002 | [Event Bus](04_communication/event_bus.md) | Approved | Implemented for local mode |
| PAI-COM-003 | [Message Protocol](04_communication/message_protocol.md) | Approved | Partially Implemented |
| PAI-COM-004 | [File Transfer Relay](04_communication/file_transfer_relay.md) | Approved | Verified for the backend broker and the Python device sender/receiver |
| PAI-COM-005 | [Live Channels and Log Tail](04_communication/channels_log_tail.md) | Approved | Verified for the server and the Python device runner |
| PAI-COM-012 | [pai-bus: the event bus as a standalone package](04_communication/pai_bus_package.md) | Approved | Implemented |
| PAI-COM-006 | [Live Terminal](04_communication/live_terminal.md) | Approved | Verified |
| PAI-COM-007 | [Push Notifications](04_communication/notifications.md) | Approved | Implemented |
| PAI-COM-008 | [SSE Streaming and the Per-User Task Event Log](04_communication/sse_streaming.md) | Approved | Verified |
| PAI-COM-009 | [Channels: live streams from a device (long-form design)](04_communication/channels_design.md) | Approved as designed | Implemented and Verified for `log.tail` |
| PAI-COM-010 | [Channels (log tail): work items](04_communication/channels_todo.md) | Approved work plan | Phase status inside the original below is not re-audited |
| PAI-COM-011 | [Notification Feed](04_communication/notification_feed.md) | Approved | Implemented |

### 05 Memory And Context
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-MEM-001 | [Memory Architecture](05_memory_and_context/memory_architecture.md) | Approved | Implemented |
| PAI-MEM-002 | [Context Management (sessions and execution context)](05_memory_and_context/context_management.md) | Approved | Implemented |
| PAI-MEM-003 | [Memory Safety Guard (anti-poisoning)](05_memory_and_context/memory_safety_guard.md) | Approved | Implemented |
| PAI-MEM-004 | [Recall for Prompts](05_memory_and_context/recall_for_prompts.md) | Approved | Implemented |
| PAI-MEM-005 | [Memory Stores](05_memory_and_context/memory_stores.md) | Approved | Implemented |
| PAI-MEM-006 | [Memory Isolation and Poisoning: Deep Audit](05_memory_and_context/memory_isolation_deep_audit.md) | Approved | Audit of an implemented feature |
| PAI-MEM-007 | [Prompt Shrinking](05_memory_and_context/prompt_shrinking.md) | Approved | Partially Implemented (planner and reply; agent loop pending) |
| PAI-MEM-008 | [Rolling Conversation Summary](05_memory_and_context/rolling_conversation_summary.md) | Approved | Implemented, off by default (verified against fakes) |
| PAI-MEM-009 | [Plan Lessons](05_memory_and_context/plan_lessons.md) | Approved | Implemented, off by default (verified against fakes) |
| PAI-MEM-010 | [Memory Inspector (dev-only admin tab)](05_memory_and_context/memory_inspector.md) | Approved | Implemented (page not rendered in a browser) |
| PAI-MEM-011 | [Memory Curation (model decides what to remember, code checks)](05_memory_and_context/memory_curation.md) | Approved | Implemented, on by default (fakes + live local model) |
| PAI-MEM-012 | [Memory Provenance (which chats a fact came from)](05_memory_and_context/memory_provenance.md) | Approved | Implemented |
| PAI-MEM-013 | [Situation (what is going on right now)](05_memory_and_context/situation.md) | Draft | **Implemented** (off by default) |
| PAI-MEM-014 | [Repair Lessons and Known Names](05_memory_and_context/repair_lessons.md) | Draft | **Not Started** |

### 06 Executors
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-EXE-001 | [Executor Architecture](06_executors/executor_architecture.md) | Approved | Partially Implemented |
| PAI-EXE-002 | [Device Executor Protocol](06_executors/device_executor_protocol.md) | Approved | Partially Implemented |
| PAI-EXE-003 | [Builtin and Server Executors](06_executors/builtin_and_server_executors.md) | Approved | `BuiltinExecutor` Implemented |

### 07 Observability
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-OBS-001 | [Tracing Architecture](07_observability/tracing_architecture.md) | Approved | Implemented |
| PAI-OBS-002 | [Execution Trace (storage and access)](07_observability/execution_trace.md) | Approved | Implemented |
| PAI-OBS-003 | [Failure Analysis (causal graph, diagnosis, replay, proposals)](07_observability/failure_analysis.md) | Approved | Implemented |
| PAI-OBS-004 | [Redaction and Sensitive Data in Traces](07_observability/redaction_and_sensitive_data.md) | Approved | Partially Implemented |
| PAI-OBS-005 | [Admin AI Assistant](07_observability/admin_ai_assistant.md) | Approved | Implemented |
| PAI-OBS-008 | [Code Review](07_observability/code_review.md) | Approved | Implemented |
| PAI-OBS-006 | [Logging, Resource Monitoring and Component Health](07_observability/logging_and_health.md) | Approved | Partially Implemented |
| PAI-OBS-009 | [Trace Overview (admin Traces: one page per request, linked traces)](07_observability/trace_overview.md) | Approved | Implemented |
| PAI-OBS-010 | [Admin Alerts (fixed rules, history, notification feed)](07_observability/admin_alerts.md) | Approved | Implemented |
| PAI-OBS-011 | [pai-trace: tracer and logging as a standalone package](07_observability/pai_trace_package.md) | Approved | Implemented |
| PAI-OBS-013 | [pai-code-review: the code review engine as a standalone package](07_observability/pai_code_review_package.md) | Approved | Implemented |
| PAI-OBS-014 | [Script View in Traces (a script like in a debugger)](07_observability/script_trace_view.md) | Approved | Implemented |
| PAI-OBS-012 | [pai-causal: the causal graph engine as a standalone package](07_observability/pai_causal_package.md) | Approved | Implemented |
| PAI-OBS-007 | [Trace Diagnostics (tool results, repeat warnings, failure fields, code references)](07_observability/trace_diagnostics.md) | Approved | Implemented |

### 08 Security
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-SEC-001 | [Authorization Pipeline](08_security/authorization_pipeline.md) | Approved | Implemented |
| PAI-SEC-002 | [Authentication and Tokens](08_security/authentication_and_tokens.md) | Approved | Implemented |
| PAI-SEC-003 | [Consent and Approval Binding](08_security/consent_and_approval_binding.md) | Approved | Implemented |
| PAI-SEC-004 | [Risk Registry and Policies](08_security/risk_registry_and_policies.md) | Approved | Implemented |
| PAI-SEC-005 | [Permissions and Scopes](08_security/permissions_and_scopes.md) | Approved | Partially implemented |
| PAI-SEC-006 | [Prompt and Plugin Guards](08_security/prompt_and_plugin_guards.md) | Approved | `PromptGuard` and `StreamingSanitizer` |
| PAI-SEC-007 | [Remote Access Rule](08_security/remote_access_rule.md) | Approved | Implemented |
| PAI-SEC-008 | [Audit Log](08_security/audit_log.md) | Approved | Partially implemented |
| PAI-SEC-009 | [Taint and Untrusted Data (security view)](08_security/taint_and_untrusted_data.md) | Approved | Implemented |
| PAI-SEC-010 | [Authorization Matrix Results (dynamic audit)](08_security/authorization_matrix_results.md) | Audit record | Verified |
| PAI-SEC-011 | [Security Code Sweep](08_security/security_code_sweep.md) | Audit record | Verified |
| PAI-SEC-012 | [CI Security Scanning](08_security/ci_security_scanning.md) | Approved | Implemented |
| PAI-SEC-013 | [Admin Password Reset Codes](08_security/admin_password_reset.md) | Approved | Implemented |
| PAI-SEC-014 | [Admin Audit Log Screen](08_security/admin_audit_log_screen.md) | Approved | Implemented |
| PAI-SEC-015 | [Two-Step Verification](08_security/two_factor.md) | Approved | Implemented |
| PAI-SEC-016 | [Registration: Admin Approval and Invite Codes](08_security/registration_approval_and_invites.md) | Approved | Implemented |

### 09 Api And Server
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-API-001 | [App Factory and Lifespan](09_api_and_server/app_factory_and_lifespan.md) | Approved | Implemented |
| PAI-API-002 | [API Routes and Middleware](09_api_and_server/api_routes_and_middleware.md) | Approved | Implemented |
| PAI-API-003 | [Admin Panel](09_api_and_server/admin_panel.md) | Approved | Implemented |
| PAI-API-004 | [Storage and Migrations](09_api_and_server/storage_and_migrations.md) | Approved | Partially implemented |
| PAI-API-005 | [User Accounts and Settings](09_api_and_server/user_accounts_and_settings.md) | Approved | Implemented with gaps |
| PAI-API-006 | [API Authorization Review](09_api_and_server/authorization_review.md) | Audit record | n/a |
| PAI-API-007 | [Saved Prompts](09_api_and_server/saved_prompts.md) | Approved | Backend implemented |
| PAI-API-008 | [Backups](09_api_and_server/backups.md) | Approved | Implemented |
| PAI-API-009 | [Chat Deletion](09_api_and_server/chat_deletion.md) | Approved | Implemented |
| PAI-API-010 | [Admin Graphs Drawn Top-Down](09_api_and_server/admin_graph_layout.md) | Approved | Implemented |

### 10 Llm And Voice
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-LLM-001 | [LLM Router and Providers](10_llm_and_voice/llm_router_and_providers.md) | Approved | Verified |
| PAI-LLM-002 | [Model Registry and Pricing](10_llm_and_voice/model_registry_and_pricing.md) | Approved | Verified |
| PAI-LLM-003 | [Usage Limits and Cost Tracking](10_llm_and_voice/usage_limits_and_cost_tracking.md) | Approved | Partially Implemented |
| PAI-LLM-004 | [Realtime Voice Pipeline](10_llm_and_voice/voice_pipeline.md) | Approved | Verified against fakes and local test doubles |
| PAI-LLM-005 | [Vision: `image.describe`](10_llm_and_voice/vision_image_describe.md) | Approved | Verified against a fake model |
| PAI-LLM-006 | [Media Generation (image, speech, video)](10_llm_and_voice/media_generation.md) | Approved | Verified against fake HTTP |
| PAI-LLM-007 | [Hybrid camera awareness plan](10_llm_and_voice/camera_awareness_plan.md) | Proposed | Not audited |
| PAI-LLM-008 | [LLM, Voice and Generation Robustness: Deep Audit](10_llm_and_voice/llm_robustness_audit.md) | Approved | Audit of implemented features |
| PAI-LLM-009 | [Token Budget and Context-Window Guard](10_llm_and_voice/token_budget_and_context_guard.md) | Approved | Implemented (step 5 admin highlight pending) |
| PAI-LLM-010 | [Reasoning levels per role](10_llm_and_voice/reasoning_levels.md) | Approved | Implemented |
| PAI-LLM-011 | [LLM providers and routes](10_llm_and_voice/llm_providers_and_routes.md) | Approved | Implemented |
| PAI-LLM-012 | [Fast planning defaults](10_llm_and_voice/fast_planning_defaults.md) | Approved | Implemented 2026-12-20 |

### 11 Agents And Automation
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-AGT-001 | [ReAct Agent Runtime](11_agents_and_automation/react_agent_runtime.md) | Approved | Verified |
| PAI-AGT-002 | [Agent Tools and Safety](11_agents_and_automation/agent_tools_and_safety.md) | Approved | Partially Implemented |
| PAI-AGT-003 | [Computer Control (agent side and contract)](11_agents_and_automation/computer_control_contract.md) | Approved | Partially Implemented |
| PAI-AGT-004 | [Watchers (long-running job monitoring)](11_agents_and_automation/watchers.md) | Approved | Verified |
| PAI-AGT-005 | [Legacy `pai.agents` (BaseAgent, AgentManager)](11_agents_and_automation/legacy_agents.md) | Deprecated | Partially Implemented stubs |
| PAI-AGT-006 | [Plan: routines, cross-device handoff, integrations, intelligence](11_agents_and_automation/routines_handoff_integrations_plan.md) | Proposed | Not audited |
| PAI-AGT-007 | [Agent Loop Bounds, Tool-Output Injection and Cost: Deep Audit](11_agents_and_automation/agent_loop_bounds_audit.md) | Approved | Audit of an implemented feature |
| PAI-AGT-008 | [Suggestions and Event Rules (PAI acts first)](11_agents_and_automation/suggestions.md) | Draft | **Not Started** |

### 12 Builtin Plugins
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-BIP-001 | [Web search built-in plugin](12_builtin_plugins/web_search.md) | Approved | Implemented |
| PAI-BIP-002 | [Maps built-in plugin](12_builtin_plugins/maps.md) | Approved | Implemented |
| PAI-BIP-003 | [Notes built-in plugin](12_builtin_plugins/notes.md) | Approved | Implemented |
| PAI-BIP-004 | [Documents: format registry and spreadsheet tools](12_builtin_plugins/documents_and_formats.md) | Approved | Implemented |
| PAI-BIP-005 | [Document uploads, index and chat attachments](12_builtin_plugins/document_uploads_index_and_attachments.md) | Approved | Implemented |
| PAI-BIP-006 | [Document OCR and `document.ask`](12_builtin_plugins/document_ocr_and_ask.md) | Approved | Partially verified |
| PAI-BIP-007 | [Service provider contract](12_builtin_plugins/provider_contract.md) | Approved | Verified |
| PAI-BIP-008 | [Built-in plugin switching and the `text` family](12_builtin_plugins/builtin_switching_and_text.md) | Approved | Verified |
| PAI-BIP-009 | [Built-in plugin layout and one contract format](12_builtin_plugins/builtin_layout.md) | Approved | Implemented |
| PAI-BIP-010 | [Provider auto mode and failover](12_builtin_plugins/provider_auto_failover.md) | Approved | Implemented 2026-12-15 (phases A to C): readiness of every provider, `auto` with an ordered fallback, circuit breaker, admin probe; phase E 2026-12-16: provider allowances and the weighted strategy (web search); phase D (generation/OCR/voice) not started |
| PAI-BIP-011 | [pai-providers: provider contract, failover chain and allowances as a standalone package](12_builtin_plugins/pai_providers_package.md) | Approved | Implemented |
| PAI-BIP-012 | [Built-in to-do list](12_builtin_plugins/todo.md) | Approved | Built: chat, API, app tab and web section |

### 13 Frontend
| ID | Document | Design status | Implementation status |
|---|---|---|---|
| PAI-FE-001 | [App Architecture and State Management](13_frontend/app_architecture.md) | Approved | Implemented |
| PAI-FE-002 | [API Client and Realtime Channels](13_frontend/api_client_and_realtime.md) | Approved | Implemented |
| PAI-FE-003 | [Device Plugin Runtime (Dart and Android/Linux native)](13_frontend/device_plugin_runtime.md) | Approved | Partially Implemented |
| PAI-FE-004 | [Feature Folders and Screens](13_frontend/feature_screens.md) | Approved | Partially Implemented |
| PAI-FE-005 | [Frontend Testing and Goldens](13_frontend/testing_and_goldens.md) | Approved | Partially Implemented |
| PAI-FE-006 | [Android Native and Linux Runner Audit](13_frontend/android_native_audit.md) | Approved | Partially Implemented |
| PAI-FE-007 | [Client Security Review](13_frontend/client_security_review.md) | Approved | Partially Implemented |
| PAI-FE-008 | [Home and Command Center](13_frontend/home_command_center.md) | Approved | Partially Implemented |
| PAI-FE-009 | [Parameterised Prompts](13_frontend/parameterised_prompts.md) | Approved | Implemented |
| PAI-FE-010 | [First-Run Server Setup](13_frontend/first_run_server_setup.md) | Proposed | Not started |
| PAI-FE-011 | [UI Redesign: Two Looks (Quiet and HUD)](13_frontend/ui_redesign.md) | Approved | Partially Implemented |
| PAI-FE-012 | [Voice Call That Outlives Its Screen](13_frontend/voice_call_bubble.md) | Approved | Implemented |
| PAI-FE-013 | [Request Timing in the Chat Progress](13_frontend/request_timing.md) | Approved | Implemented |
| PAI-FE-014 | [Activity Feed in the Chat](13_frontend/activity_feed.md) | Approved | Implemented |
| PAI-FE-015 | [Opening a Document from the Documents Tab](13_frontend/document_open.md) | Approved | Implemented |
| PAI-FE-016 | [PAI Dev: Desktop App from the Checkout](13_frontend/pai_dev_desktop.md) | Approved | Implemented |

## Architecture Decision Records
| ADR | Title | Status |
|---|---|---|
| [ADR-0001](99_architecture_decisions/ADR-0001-design-docs-vs-docs-folder.md) | `design_docs/` for designs, `docs/` for guides | Superseded in part by ADR-0005 |
| [ADR-0005](99_architecture_decisions/ADR-0005-engineering-designs-live-in-design-docs.md) | Engineering designs live in `design_docs/`; `docs/` keeps only guides | Accepted |
| [ADR-0002](99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md) | Take only part of the typed-dataflow proposal | Accepted |
| [ADR-0003](99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md) | Fan-out aggregation: registered aggregators only | Accepted (direction) |
| [ADR-0004](99_architecture_decisions/ADR-0004-fan-out-security-settings.md) | Fan-out limits are security settings | Proposed |
| [ADR-0006](99_architecture_decisions/ADR-0006-plan-scripts-run-in-own-interpreter.md) | Plan scripts run in an interpreter of our own | Accepted |

## Operational guides kept in `docs/` (not designs; index: [docs/README.md](../docs/README.md); see ADR-0005)
[ci-workflows](../docs/developer_guides/ci-workflows.md), [cloud-infa-integration](../docs/user_guides/cloud-infa-integration.md) (operator guide for the managed cloud server; design in [PAI-DEV-007](03_device_management/managed_cloud_server.md)), [configuration-and-secrets](../docs/installation/configuration-and-secrets.md), [contribution](../docs/developer_guides/contribution.md), [deploy-gcp](../docs/installation/deploy-gcp.md), [local-development](../docs/getting_started/local-development.md), [local-models](../docs/installation/local-models.md), [test](../docs/api_reference/test.md) (REST testing guide), [testing](../docs/developer_guides/testing.md), [update-setup](../docs/installation/update-setup.md).

## Status definitions
Design: Proposed, In Review, Approved, Deprecated, Superseded. Implementation: Not Started, In Progress, Partially Implemented, Implemented, Verified. "Not yet audited" means the source was not read; nothing is claimed. Open issues: [ISSUES.md](ISSUES.md). See [README.md](README.md) section 6.

## Maintenance
See [README.md](README.md). Run the link check in section 10 of that file after every change.

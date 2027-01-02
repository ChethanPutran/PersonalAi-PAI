# Durable State: Event Log, Artifacts, Checkpoints, Auto-Resume

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-025 |
| Title | What survives a server restart, and what should (event log, artifacts, checkpoints, automatic resume) |
| Module | [01 Orchestration](../README.md) |
| Status | Proposed |
| Implementation status | **Partly implemented**: 5.2 (persisted artifacts) built 2026-12-13; 5.3 (auto-resume) built 2026-12-13 behind `orchestrator.auto_resume_interrupted` (off); 5.1 (event log reachability) built 2027-01-02 as the compose profile `durable-events` (off) |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 0.2 |
| Related | [plan_persistence.md](plan_persistence.md) (PAI-ORCH-020), [large_value_spilling.md](large_value_spilling.md) (PAI-ORCH-009), [task_lifecycle.md](task_lifecycle.md), [../dag_planner/staged_planning.md](../dag_planner/staged_planning.md), [../../03_device_management/remote_execution.md](../../03_device_management/remote_execution.md) |
| Implementation references | `event_bus/task_log.py` (`InMemoryTaskEventLog`, `JetStreamTaskEventLog`, `build_task_event_log`), `config/models/task_events.py`, `server/lifespan.py` (log wiring), `transfer/artifacts.py` (`ArtifactStore.start`), `plans/resume.py`, `orchestration/orchestrator.py` (`prepare_resume`, `run_resume`), `orchestration/plan_records.py` (`interrupt_running`), `storage/repositories/plan.py` (`mark_live_interrupted`), `tasks/manager.py` (`recover_unfinished`) |

## 2. Problem Statement

A restart today loses part of a running request and keeps another part, and the line between them is accidental:

| State | Survives a restart? | Where |
|---|---|---|
| Plans (steps, status, outcome) | Yes; a plan that was running becomes `interrupted` | `plans` table, `mark_live_interrupted` at startup |
| Each step's last completed output | Yes | `task_attempts` (read by `prepare_resume`) |
| Tasks | Yes; unfinished ones are re-queued, a non-retryable one that reached a device is failed, never re-sent | `tasks` table, `TaskManager.recover_unfinished` |
| Per-user task event stream (SSE replay) | **No** by default: in-memory ring buffer (`task_events.backend: memory`). `jetstream` exists and is tested but is off (`event_bus.nats_enabled: false`) | `task_log.py` |
| Artifacts (server-produced and staged files) | **Yes since 2026-12-13** (sidecar metadata, TTL unchanged; ISS-0268); before it `start()` deleted every `art_*` file (ISS-0002) | `transfer/artifacts.py` |
| Values passed between steps over 64 KiB | Texts are kept in the `ArtifactStore` for an hour and survive a restart; other values never exist (`reference_too_large`) | `tasks/kept_values.py`, `planning/references.py` |
| What the staged planner saw between stages, approvals, taint | No (approvals deliberately so) | in memory |
| A resumed request | Only when the user calls `POST /plans/{id}/resume`; nothing resumes one by itself | `plans/resume.py` |

Consequences: a client that reconnects after a restart cannot replay what it missed; a file a step produced is gone although the plan that needs it is resumable; a user must notice an interrupted plan and resume it by hand.

## 3. Goals and Non-Goals

Goals
1. A reconnecting client can replay missed task events after a restart where the operator runs NATS; where not, the behaviour is unchanged and says so.
2. An artifact that a resumable plan depends on survives a restart (bounded, owner-checked, still expiring).
3. An interrupted plan can resume on its own, only where it is safe, behind a flag, and never past a confirmation.

Non-goals: a general workflow engine or checkpoints inside one device action; exactly-once execution (the device-side idempotency key and `StaleTaskWrite` remain the guard); multi-instance backends beyond what JetStream already gives; encrypting artifacts at rest (stays "use disk encryption", as today); resuming across a plugin or manifest change.

## 4. Current Implementation (verified)

- **Event log.** `build_task_event_log` returns `InMemoryTaskEventLog` unless `task_events.backend` is `jetstream`; if JetStream is unreachable it logs a warning and falls back to memory. `JetStreamTaskEventLog` keeps `max_msgs_per_user` (1000) for `max_age_seconds` (24 h) per subject `pai.tasks.<user_id>` and subscribes with `DeliverPolicy.NEW`; replay after a reconnect uses the client's `Last-Event-ID` (or `?after=`) on `GET /tasks/events`. `docker/docker-compose.yml` defines a `nats` service (single node, `nats_data` volume; it runs with `-js`) and `compose.yaml` / `compose.dev.yaml` have none.
- **Artifacts.** Ids are `art_<16 hex>`, owner checked on every read, TTL 1 h, at most 20 per user, a created text artifact at most 256 KiB, files 0600 in a 0700 directory. `start()` unlinks every `art_*` file because nobody can own them after a restart.
- **Resume.** `prepare_resume` accepts only an `interrupted` plan, claims it (`superseded`, atomic, so two resumes cannot both run), loads the stored outputs of completed steps (`latest_completed_outputs`), and `run_resume` runs only what is left through the normal path: authorization, confirmation and audit as for a new request. No approval is carried over.
- **Tasks.** `recover_unfinished` re-queues CREATED, INITIALIZED and in-flight tasks; a paused task comes back behind the confirmation gate; a task that is not retryable and had been dispatched is failed ("Interrupted by a restart (not retryable)").

### 4a. Three restart features today, and where they should end up (owner note, 2026-12-13)

Three pieces deal with "a request was running when the server stopped", and they grew at different layers:

| Feature | Layer | Trigger | State |
|---|---|---|---|
| **Task recovery** (`TaskManager.recover_unfinished`) | tasks (it only knows `tasks` rows) | automatic at startup | built |
| **Plan resume** (`POST /plans/{id}/resume`, `prepare_resume`) | a whole plan | the user | built; since ISS-0269 it joins tasks recovery already owns |
| **Auto-resume** (5.3 below) | a whole plan | automatic at startup, behind a flag | designed, built after the ISS-0269 fix |

They overlap on purpose for now: recovery finishes what was already in flight, resume (or auto-resume) runs the rest of the plan. The overlap was the cause of ISS-0269 (two owners of one step).

**Future direction (not started; do it only after auto-resume has run for a while and the tests pin the behaviour): merge and split.**
- **One restart reconciler** that owns every step of every RECORDED plan after a restart and decides per step: finished (reuse the stored output), in flight (wait for the device or re-send under the same key), not started (run it), may already have run and cannot be repeated (stop and ask the user). The rules recovery and auto-resume each carry today (not retryable and already on a device, paused, owner, usage limit) would then exist once.
- **Task recovery stays, but narrower**: only for tasks that belong to no recorded plan (a schedule, an agent's tool call, `execute_action`; plans are not recorded for those, see `plan_persistence.md` limitation 1). A task that belongs to a plan (its idempotency key matches a plan row's `request_id`) is left to the reconciler.
- **Manual resume becomes the same reconciler called for one plan on demand.**

Why not merge first: recovery is working and tested code that runs at every startup; narrowing it without the resume/recovery tests (`tests/integration/test_resume_vs_recovery.py`) would be rewriting it without a safety net.

## 5. Proposed Design

Three independent changes. Each can ship alone; none changes what an action may do.

### 5.1 Event log: make the durable backend reachable (no new code path)

The code exists. What is missing is a way to turn it on and a statement of what changes.
- Add the `nats -js` service that `docker/docker-compose.yml` already has to `compose.yaml` / `compose.dev.yaml` behind a compose profile (`durable-events`), not started by default. Document the three settings together: `event_bus.nats_enabled: true`, `event_bus.nats.url`, `task_events.backend: jetstream`.
- `GET /system/health` (admin) reports which backend is actually active (`memory` after a fallback is the case an operator most needs to see). The fallback already logs; surface it.
- Decide and record: DeliverPolicy `NEW` stays (replay is the client's explicit `Last-Event-ID`, not a server push).
- Tests: `tests/task_events/test_task_events_jetstream.py` already runs against a real JetStream container and is skipped when Docker or the image is missing; add one that asserts the fallback is reported by the health route.

### 5.2 Artifacts that survive a restart (settles ISS-0002, prerequisite for ISS-0001)

**Built 2026-12-13 (ISS-0268), with one change from the first proposal: a sidecar file per artifact instead of a database table.** The store is a synchronous directory of files used from async code; a table would have needed an async repository in front of a synchronous API, and the sidecar gives the same guarantees with no migration. The proposal's open question (how to split sync and async) disappears.

- Each artifact `art_<id>` has a sidecar `art_<id>.json` (0600) with `v`, `id`, `user_id`, `name`, `size`, `sha256`, `media_type`, `expires_at`, `origin`. It is written atomically (temp file + rename) and only AFTER the data file is in place, so a crash between the two leaves an orphan data file (removed at start), never a sidecar pointing at nothing. If the sidecar write fails, the data file is removed and the error is raised.
- `start()` keeps an artifact only when the sidecar parses and validates (id matches its file name, `v == 1`, user, name, media type, 64-hex checksum, size and expiry have the right types and bounds, at most 16 KiB), the data file exists, is not a symlink and has the recorded size, and `expires_at` is still in the future. Everything else under `art_*` (orphans, bad or expired sidecars, temp files) is deleted. The data path is always derived from the id; a `path` in a tampered sidecar is never used.
- The owner check, quota (20 per user, restored artifacts count), the 256 KiB cap for created text and the TTL are unchanged. A restart does not extend the TTL (the recorded `expires_at` stands).
- The checksum is re-verified the first time a restored artifact is read (`get`): a mismatch deletes both files and answers "not available". Artifacts created in this process are not re-hashed.
- `remove` and `sweep` delete the sidecar with the file.
- ISS-0001 (spill over 64 KiB) becomes implementable on top of this: a spilled value is an artifact, so it survives a restart exactly as long as the resumable plan can use it. It stays a separate change.
- Tests: `tests/transfer/test_artifact_persistence.py`.

### 5.3 Automatic resume of interrupted plans (behind a flag)

`orchestrator.auto_resume_interrupted` (default off) with `auto_resume_max_age_minutes` (default 30) and `auto_resume_max_per_start` (default 5).

At startup, after `_sweep_interrupted_plans` marks plans `interrupted`, a background pass considers each interrupted plan newer than the max age and resumes it through the SAME `prepare_resume` / `spawn_resume` path as the route (claim, stored outputs, normal authorization). Eligibility is conservative and decided from stored data only:
1. The plan has stored steps (`tasks` not empty) and an owner.
2. No remaining (not completed) step is `irreversible` per its manifest `sideEffects` (`TaskManager.contract_for` reads it), and none was dispatched before the restart without a result (`dispatched_at` set, no stored output): it may already have run, so the user decides. `requires_confirmation` is not a reason to skip: resuming asks the user again through the normal dialog, which is the point.
3. The request did not come from a voice origin and is not an agent's plan (agents manage their own state).
4. The plan has been interrupted once: a plan whose resume was itself interrupted is not resumed again automatically (`version >= 3` or a `resumed` mark in `extra`), so a crash loop cannot replay a plan forever.
5. The user is within their usage limit and the plugins it needs are still enabled; otherwise it stays `interrupted` for a manual resume with the reason in the log.

An automatic resume is announced to the user (a notification through the existing `PushNotifier`: "Resumed your request after a restart: <goal>"), is audit-logged with `origin: auto_resume`, and appears in the plan timeline as a plan of kind `resume`. It never approves anything: every confirmation still waits for the person.

**As built (2026-12-13).** `plan_row` now records the request's `origin` in the plan's `extra`; `PlanRepository.interrupt_live()` returns the ids the startup sweep moved, and only those plans are considered. The pass runs after task recovery and the sweep, and relies on adoption (`plan_persistence.md` 4a step 6): a step recovery still owns is joined, one it refused to re-send (not retryable and already on a device) fails with its reason instead of being sent again, so there is no separate "dispatched without a result" check. Differences and limits:
- Rule 2 is decided from manifests: a remaining step whose capability ANY known manifest declares `sideEffects: irreversible` keeps the plan manual. A built-in declares no `sideEffects`, so a built-in that asks first (`requires_confirmation`: outside services, transfers, money) is treated the same way (ISS-0271). Since 2027-01-01 the table in `security/risk/effects.py` (`safe_to_repeat`) decides as well, because no plugin declares `sideEffects`: a remaining `files.delete`, `notifications.send`, `shell.exec` or unknown capability keeps the plan manual (ISS-0520).
- Rule 3: only `origin == user_direct` is resumed (`RESUMABLE_ORIGINS`); voice, agents, schedules, plugins and plans recorded before origins existed stay manual.
- Rule 4: a plan of kind `resume` (or marked `auto_resume`) is never resumed again.
- Age is measured from the newest sign of life, a finished step attempt, else the plan's creation (the sweep's own timestamp is "now"), so a plan with no activity for longer than `auto_resume_max_age_minutes` is left manual (ISS-0271).
- Rule 5: the usage limit is checked (`UsageGuard.check`); a step whose capability no manifest or built-in knows any more, or whose built-in plugin the user switched off, keeps the plan manual (`capability_unavailable`). Whether a DEVICE still has the plugin enabled is NOT checked (devices are still reconnecting at startup): such a step fails through the normal path and the reply says so.
- Notification: a push to the owner's tokens when push is configured, and the outcome is appended to the plan's chat session with `origin: auto_resume`. An audit event `plan_auto_resumed` (metadata `origin: auto_resume`, old and new plan id, request id) is written, besides the log line and the `auto_resume` mark on the new plan.

Not done by design: resuming plans interrupted by anything but a server stop; re-sending a step whose outcome is unknown.

## 6. Design Alternatives

| Option | Rejected because |
|---|---|
| Persist the event log in PostgreSQL | A second event system next to JetStream; SSE replay needs ordered per-user streaming, which JetStream already provides |
| Store artifact bytes in the database | Large blobs in the main DB; the file store already has permissions and a size policy |
| Make artifacts permanent | They are scratch files with a TTL on purpose; a permanent file is a document (`document.*`) |
| Resume every interrupted plan automatically | A step that may already have run (unknown outcome) must not be re-sent without the user; the flag plus the eligibility rules keep the user in charge |
| Checkpoint inside a running device action | The device owns that state; the idempotency key already protects a re-send |

## 7. Implementation Plan

| Step | Task | Status |
|---|---|---|
| 1 | 5.1: compose profile, config documentation, health reports the active log backend, test | Done 2027-01-02 |
| 2 | 5.2: sidecar metadata, `start()` reconciliation, write order, checksum re-check, tests | Done 2026-12-13 |
| 3 | 5.3: config fields, eligibility function (pure, unit tested), startup pass, notification, audit origin | Done 2026-12-13 (audit event added in ISS-0271) |
| 4 | Integration test: interrupt a plan, plan resumes once, an irreversible step keeps it manual | Done 2026-12-13 (`tests/integration/test_auto_resume_pass.py`, including `initialize()` with the flag off and on) |
| 5 | Update `plan_persistence.md` limitation 4, ISS-0002, `PROJECT_STATUS.md` | Not Started |

## 8. Implementation Status

- 5.2 Persisted artifacts: **built** 2026-12-13 (`transfer/artifacts.py`, sidecar files, ISS-0268).
- 5.1 Event log reachability: **built** 2027-01-02. `pai-nats` in `compose.yaml` / `compose.dev.yaml` behind the profile `durable-events`; the backend waits for it only when the profile is on (`depends_on` with `required: false`). The admin health page (`GET /admin/system`, Resources) has a "Task event log" card, degraded after a fallback to memory (not the public `/system/health`, which tells nothing about the server). Guide: `docs/installation/durable-events.md`. Tests: `tests/task_events/test_task_events_health.py`. The card shows what was chosen at start: a broker lost later is not reflected.
- 5.3 Auto-resume: **built** 2026-12-13, flag off (`pai/plans/auto_resume.py`, `pai/orchestration/auto_resume.py`, ISS-0270). Differences from the text above: see 5.3 "As built".

## 9. Testing and Validation

Per step as listed. The restart tests use the existing in-process app restart pattern (`tests/server/test_plans_api.py`, `test_a_restart_marks_plans_that_were_running_as_interrupted`). The parallel test runner is enough; JetStream tests stay skipped without a server.

## 10. Known Limitations and Future Work

- Without NATS the event stream stays in memory (5.1 only makes the durable option reachable).
- A plan recorded as `tasks_truncated` cannot be resumed (existing rule).
- Auto-resume handles a server restart only; a device that loses a task is covered by the reconnect and heartbeat reconciliation ([remote_execution.md](../../03_device_management/remote_execution.md) 5.1).
- Approvals, taint marks and the staged planner's transient data are not persisted; a resumed request asks again and re-derives.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-13 | 0.2 | 5.2 built as sidecar files, not a table | ISS-0268 |
| 2026-12-13 | 0.1 | Initial proposal | Delivery item 7 |

## 12. References

[plan_persistence.md](plan_persistence.md), [large_value_spilling.md](large_value_spilling.md), `design_docs/ISSUES.md` ISS-0001, ISS-0002.

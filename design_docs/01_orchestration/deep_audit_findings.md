# Deep Audit 2026-12-11: Orchestration Findings

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-015 |
| Title | Line-level audit of orchestration, planning, tasks and scheduler: findings with reproductions |
| Module | [01 Orchestration](README.md) |
| Status | Approved (audit record) |
| Implementation status | n/a (findings, not a feature) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [test_traceability.md](test_traceability.md), [request_pipeline.md](request_pipeline.md), [capability_routing.md](capability_routing.md), [task_graph_design.md](dag_planner/task_graph_design.md), [dependency_resolution.md](dag_planner/dependency_resolution.md), [task_lifecycle.md](execution_engine/task_lifecycle.md), [scheduled_actions.md](task_scheduler/scheduled_actions.md), [ISSUES.md](../ISSUES.md) |
| Method | Source read line by line (`orchestrator.py` `_run`/`_execute_plan`/`execute_action`, `capability_router.py`, `capability_resolver.py`, `device_selector.py`, `execution_context.py`, `planning/{goal_decomposer,planner,plan_verifier,dag_scheduler,references,taint,artifacts}.py`, `tasks/{manager,models,store}.py`, `scheduler/*`) plus dynamic reproductions with fakes and in-memory SQLite or the in-memory `TaskStore`. No network, no running stack, no source changes. |

Evidence labels: **confirmed** = reproduced by running code or read at the cited line; **refuted** = checked and found not to be a problem; **unverified** = reasoned from the code but not run.

Scratch reproductions (not part of the repo, kept outside it): `a_roundtrip.py`, `b_adversarial.py`, `c_precond.py`, `d_sched.py`, `d2.py`, `e_status.py` and the pytest files `t/test_deep.py`, `t/test_deep2.py` (rig from `tests/integration/rig.py`) in the auditor's scratch folder. Each finding below states the observed output so it can be re-created.

## 2. Test runs (2026-12-11)

| Command | Result |
|---|---|
| `.venv/bin/python -m pytest tests/orchestration tests/planning tests/tasks tests/scheduler -q` | 730 passed, 32 deselected (live tests), 16 s |
| `.venv/bin/python -m pytest tests/integration/test_device_dag_flow.py test_task_controls.py test_retry_idempotency_recovery.py test_retry_visibility.py test_recovery_repository.py -q` | 26 passed |
| Reproduction scripts and 8 reproduction tests above | all ran; outputs quoted per finding |

## 3. Findings

Severity: High = a safety rule can be skipped on a real path; Medium = wrong behaviour users or operators will meet; Low = edge case, debt or defence in depth.

### 3.1 Safety and approval

| # | Type | Sev | Finding | Evidence | Suggested fix |
|---|---|---|---|---|---|
| F1 | bug | **High** | Built-ins that "ask first" (`TaskManager.confirming_builtins`, filled from every built-in with `requires_confirmation`: `notes.delete`, bulk note tags, `document.generate_*`, `image.describe`, URL readers in `web_search`, OCR by vision, `transfer.*`) are gated **only** in `TaskManager.run`. `TaskOrchestrator.execute_action` (used by agents, slash commands and the admin tester) skips authorization for built-ins (`if target.requires_device`) and never consults `confirming_builtins`, so the task is created with `requires_confirmation=False` and submitted: it runs without the dialog. Agents can be granted any capability except `agent. chat. watch. transfer. channel.` (`agent/tools.py` `DENY_PREFIXES`), so `notes.delete` and `document.generate_*` (costs money) are reachable, and an agent reads untrusted tool output (prompt-injection path). Plugin capabilities on the same path are authorized and gated. | confirmed by reading `orchestrator.py` 1417-1470 vs `tasks/manager.py:697`; reproduced the shape in `t/test_deep.py::test_T2`: `run()` path -> `paused`, `create_task`+`submit` path -> `completed`, device invoked. I did not drive a full `execute_action` call. | Move the `confirming_builtins` check into one method called from both `run` and `execute_action` (or into `create_task`), with the same taint and pre-approval rules; add a test next to `tests/consent/test_builtin_confirmation.py`. |
| F2 | gap | Medium | A schedule of a built-in that asks first is accepted and reported as needing no consent: `ScheduleValidator.preflight` returns `allow` for any non-device executor (`validation.py`), but at fire time `TaskManager.run` pauses it behind the dialog (`manager.py:697`, `context.pre_approved` is False). `_execute_job` waits `timeout 60 + _RUN_GRACE_SECONDS 120` = 180 s, then cancels and records `failed: timed out`; the user gets an unexpected approval prompt on every firing. Catalog says `requires_consent: false`. | confirmed by reading; not run end to end. | Make `preflight` return `approval_required` for `confirming_builtins` so standing consent applies, or refuse them. |
| F3 | bug | Low | ISS-0016 reproduced, but only for the in-memory `TaskStore` (tests, dev): with `pre_approved=True` and tainted inputs the task has `requires_confirmation=True` yet runs without pausing, because `_confirm_gate` returns on `task.authorization.pre_approved` (step 1) before the taint check, and `apply_authorization` sets that flag from the context before it knows about taint. Production uses `TaskRepository`, which reloads `TaskAuthorization.pre_approved` as False (`Field(exclude=True)`, `tasks/models.py:301`), so it asks. | `t/test_deep.py::test_T3`: `status completed requires_confirmation True device invokes: 1`. | In `apply_authorization` set `pre_approved=False` when tainted; in `_confirm_gate` test taint first. |
| F4 | gap | Low | `ref_denied` / `NO_REF_PARAMETERS` / `PATH_LIKE_PARAMETERS` match exact lowercase names. `Device`, `deviceId`, `target`, `host` and the real camelCase path parameter `outputPath` (`camera.capture|record`, `screen.capture`) are not blocked. Not a bypass: taint still forces a fresh once-only approval for any value from an untrusted producer, and device-choosing parameters in real manifests are `device_id` / `to_device`. | `b_adversarial.py` section 5 (`files.write.Device: NO ISSUES`); manifest scan for `outputPath`. | Case-fold and also match the camelCase forms, or declare the parameter kind in the manifest. |
| F5 | gap | Low | `find_refs`/`_contains_ref` stop looking at depth 8, so a `$ref` nested 9 levels deep is not flagged by the decomposer, the verifier or the scheduler and is handed to the plugin as a literal dict. It is never resolved, so no value flows (no taint or confirmation bypass). | `b_adversarial.py` section 2: `find_refs: {}`, `verifier: []`, `t2 params passed literally: [True]`. | Walk iteratively with no depth cap, or reject any structure deeper than N. |
| F6 | bug | Low | `_walk` in `references.py` treats `token.isdigit()` as a list index. `/a/²` raises an unhandled `ValueError` (not `RefError`) and the task fails with the raw Python message; an Arabic-Indic digit is accepted as index 3. | `a_roundtrip.py`: `'²' NON-RefError ValueError ...`, `'٣' -> 40`. Scheduler run: `ValueError: invalid literal for int() with base 10: '²'`. | `token.isascii() and token.isdigit()`. |
| F7 | mismatch | Medium | ISS-0029 refined. `GoalDecomposer._check_precondition` **has** a caller (`goal_decomposer.py:1008`) but is a no-op for every real manifest: it reads `precondition` from the parameter schema (the router puts it beside `parameters`), compares `type == "command_prefix"` (manifests say `commandPrefix`), and reads `available[cap]["metadata"]` (the router key is `plugin_metadata`). Plan-time shell whitelist does not exist; the device-side check and the always-ask rule remain. | `c_precond.py`: `'rm -rf /tmp/x'` and `'ls; rm -rf /'` **ACCEPTED at plan time** with a router-shaped entry whose whitelist is `[ls, cat]`; the same function rejects them when handed its own expected shape. | Read `entry["precondition"]`, `commandPrefix`, `allowedPrefixesRef` and `plugin_metadata`; add a test with the real manifest. |

### 3.2 Concurrency, retries, cancellation, recovery

| # | Type | Sev | Finding | Evidence | Suggested fix |
|---|---|---|---|---|---|
| F8 | bug | Medium | Idempotency join is find-then-create, not atomic. Between `find_by_idempotency_key` and `create_task` `run()` awaits capability resolution, device selection and authorization. Two concurrent `run()` calls with the same `request_id:spec_id` both pass the find and both execute. The database has no unique constraint (`idempotency_key` is not a column, only inside the JSON payload). The chat route's in-memory `IdempotencyRegistry` (per process, 600 s) hides this for `POST /chat` with an `Idempotency-Key`; other callers (agents, re-drive) are not covered. | `t/test_deep2.py::test_T1c` (resolver that yields): `tasks with that key: 2 device invokes: 2`. Without the yield the rig serialises and shows 1 (`test_T1a`), so the window needs real I/O. | Per-key in-process lock plus a unique indexed `idempotency_key` column. |
| F9 | mismatch | Low | The key ignores content. A second `run()` with the same `request_id` and spec id but a different capability or parameters joins the first task and returns its result, reporting success without executing the new action. Reachable by reusing an `Idempotency-Key` after the registry's 600 s replay window with a different goal in the same session (the request id is the key). `execute_action` is safe: its key hashes capability and parameters. | `t/test_deep.py::test_T1b`: second run `success True`, device invokes before/after = 2/2. | Include a hash of capability + resolved parameters in the key, or compare and fail on mismatch. |
| F10 | bug | Medium | Timeouts and caller cancellation do not stop device work. `_run_pausable` only cancels the local await on timeout, and the `CancelledError` branch of `_execute` (DAG cancelled by `CHAT_TIMEOUT_SECONDS` or a client disconnect) marks the task cancelled; neither calls `_cancel_on_executor`/`CONTROL` (only `TaskManager.cancel` does). The invoke frame carries no deadline. Result: the record says failed/cancelled while the device keeps running, and a timeout on a retryable capability re-sends the call (device does not de-duplicate: ISS-0018). | `t/test_deep.py::test_T4`: result `Device dev-1 did not respond in 0.5s`; frames the device received: `['invoke:none']` only (no control frame). | On timeout/cancel after dispatch call the same cancel path as `TaskManager.cancel`; send a deadline in the invoke frame. |
| F11 | gap | Low | A once-approved action that fails transiently asks the user again on every retry: `requires_confirmation` stays True across attempts (only `confirmation` is cleared), no grant exists for "once". Fail-closed but noisy. | `t/test_deep2.py::test_T6`: `approvals needed: 3 awaiting_confirmation events: 3 final failed`. | Decide the rule: an approval covers the attempts of that run, or retries of confirmed tasks are not automatic. |
| F12 | perf | Medium | `find_by_idempotency_key` loads **every** task of the user+session through `store.list` (no limit, payload JSON decoded per row) on each `run()` and `execute_action()`; `DAGScheduler._runtime_ids` and `cancel` do the same. One chat session accumulates tasks, so cost per step grows linearly with session age. | read: `tasks/manager.py:271-277`, `storage/repositories/task.py` `list`; not benchmarked. | Indexed lookup by key (see F8). |
| F13 | bug | Low | `DAGScheduler._runs[request_id]` is a plain assignment: two overlapping `execute()` calls with one request id overwrite each other, and the first to finish pops the other's live entry (admin cancel/kill then answer NOT_FOUND). Duplicate task ids inside one call are collapsed silently (first task never runs, run reports completed) if the verifier is bypassed. | `b_adversarial.py` section 1: `scheduler ran: [('a','files.write')]`, status completed; `_runs` by reading `dag_scheduler.py:233,417`. | Raise on duplicate ids; refuse a second live run with the same id. | Overlap registry fixed 2026-12-12 (ISS-0234).
| F14 | refuted | - | "Retry vs cancel race": cancel during the backoff window works. | `t/test_deep.py::test_T5`: after `cancel` in `retrying`, final `cancelled`, device invokes stay 1, `_running_tasks` empty. Also covered by `test_retry_visibility.py::test_cancel_during_backoff` (passes). | - |
| F15 | refuted | - | Recovery double-execution of finished tasks and of non-retryable dispatched tasks. | `test_retry_idempotency_recovery.py` (7) and `tests/tasks/test_retryable_optout.py` pass; code `recover_unfinished` reads as documented. | - |
| F16 | debt | Low | `TaskRepository.recover_orphaned` is dead code (its docstring says `TaskManager._on_initialize` calls it; that now calls `recover_unfinished`). Only a test uses it. | `grep -rn recover_orphaned src tests`. | Delete or document. Deleted 2026-12-12 (ISS-0231). |
| F17 | bug | Low | `TaskSpec.retry_count` is really the retry budget and 0 means "use the default 3": `max_retries=task_spec.retry_count or default_max_retries` (`manager.py:184`). `scheduler_service` notice tasks pass `retry_count=0` meaning none and get 3. Retryability is the manifest's `retryable` flag, not this field. | read. | Treat `None` as default and 0 as none. |

### 3.3 Scheduler

| # | Type | Sev | Finding | Evidence | Suggested fix |
|---|---|---|---|---|---|
| F18 | bug | Low | Interval schedules drift. `_advance` computes the next run from `now` (the tick that noticed), not from the due time, so every period is rounded up to the 15 s tick: 70 s fires every 75 s, 100 s every 105 s. | `d2.py`: `interval 70s ... fires/day 1151 vs ideal 1234; gaps [75.0]`, `100s -> 105.0`. (60 s and 3600 s are multiples of 15 and look fine.) | `next = max(due_at + step, ...)` anchored on the previous due time. |
| F19 | bug | Low | Fall-back DST double fire: a daily `30 1 * * *` in `America/New_York` fires at 05:30Z **and** 06:30Z on 2026-11-01. Spring-forward is handled (02:30 on 2026-03-08 runs at 03:00 local). | `d_sched.py` output. | Dedupe by local wall time, or document. |
| F20 | gap | Low | Reminder schedules skip the plugin limits: 6-field cron (seconds) is allowed and the interval floor is 10 s while the loop ticks every 15 s. With `catch_up="all"`, `* * * * * *` replays 16 reminders in one tick (`MAX_REPLAY_PER_TICK` 50). The reminder branch of `validate` also skips `_check_parameters` and the `$ref` check (a reference would be delivered as a literal object; no value flows). | `d_sched.py`: `fresh replays in ONE tick: 16`; `validation.py` early return for reminders. | Apply the 5-field and 60 s rules to reminders too. |
| F21 | bug | Low | `_last_undeliverable` is set but never cleared: after the first "device offline" record, later outages with the same reason are not recorded or audited again, and the dict grows by one entry per schedule. | read: `scheduler_service.py:641-646`, no other reference. | Clear on a successful fire. |
| F22 | gap | Low | Firing is at-least-once across a crash: the job is started, then `_advance` runs, but the row only commits at the end of the tick; the key `schedule:<id>:<now>` uses the tick time for normal (non-replay) fires, so after a restart the same occurrence has a different key and is not de-duplicated. Postgres `FOR UPDATE SKIP LOCKED` is real; on SQLite it is a no-op (single process assumed). The row lock is held across push and notify network calls in the tick. | read: `scheduler_service.py` `_tick`, `_fire_action`, `repository.find_due`. Not reproduced. | Key by the due time; commit per schedule. |
| F23 | perf | Low | `_plan_replay` is synchronous CPU in the event loop: a 400-day outage on `*/5 * * * *` with a grace window scans 10 000 occurrences, about 1.5 s per due schedule per tick. | `d_sched.py`: `400-day outage ... ms 1509`. | Compute the first in-window run arithmetically for cron too, or yield. |
| F24 | doc | Low | A one-shot schedule that needs consent and has none is recorded `skipped_no_consent`, its `next_fire_at` becomes None and it is disabled for good (`_advance`). The user is notified once. | read: `_fire_action` -> `_advance` -> `next_at is None`. | Document, or keep it enabled until `fire_at` + grace. |

### 3.4 Routing and models

| # | Type | Sev | Finding | Evidence | Suggested fix |
|---|---|---|---|---|---|
| F25 | bug | Low | `DeviceSelector.select(targets=[])` has a mutable default and tests `if targets is None`, so the "ask the router" fallback is dead; calling it without targets raises `RuntimeError`. The preferred device is only honoured through the router's ranking (`targets[0]`). | `e_status.py`: `select() without targets: RuntimeError ...`. Callers always pass targets. | `targets: Optional[...] = None`. |
| F26 | bug | Low | `CapabilityResolver.get_status` does not await `capability_router.get_status` / `plugin_manager.get_status` (both `async`), returning a dict of coroutines; `TaskOrchestrator.get_status` embeds it (no HTTP caller found). | `e_status.py`: `{'plugin_manager': 'coroutine', 'capability_router': 'coroutine'}`, not JSON serializable. | `await` both. |
| F27 | doc | Low | `TaskSpec.requires_confirmation` / `confirmation_reason` are documented as "populated from the capability schema at decompose time" but never set on the planner path (`goal_decomposer.py:927` is a TODO; the spec kwargs set only timeout, retryable, device). Real gating comes from authorization (plugins) and `confirming_builtins` at run time. `create_task` copies the spec's value, so hand-built specs can carry it. | grep `requires_confirmation` in `planning/`. | Fix the comment/doc or implement the TODO. |
| F28 | mismatch | Low | `TaskSpec.to_dict` omits `requires_confirmation`, `confirmation_reason`, `retryable` (reproduced), but nothing in `src/` calls `TaskSpec.from_dict` outside `Plan.from_dict`, which nothing calls: the round trip is a dead path. See section 4 (ISS-0007). | `a_roundtrip.py`; `grep -rn "from_dict" src`. | Add the three fields or delete the dead methods. |
| F29 | doc | Low | Slash command failures echo the raw exception text to the user (`_handle_command`: `f"/{cmd.name} failed: {exc}"`). | read: `orchestrator.py` ~ line 351. | Map through `explain_error`. |
| F30 | refuted | - | Plan naming an unshown capability (capability retrieval) bypasses checks. | `_normalize_tasks` validates against the **full** list; `missing_from(shown)` only triggers a re-plan (`goal_decomposer.py:551-557`), recursion is bounded (`_show_all`); the verifier re-checks routability. Capability is still one the user owns. Tests: `test_capability_select.py`, `test_llm_capability_select.py`. | - |

## 4. Existing issues re-checked

| ISS | Verdict | Evidence |
|---|---|---|
| ISS-0001 | CONFIRMED | `references.py` `MAX_INLINE_BYTES=64*1024`, `resolve_parameters` raises `reference_too_large`; `test_resolve_refuses_what_cannot_be_passed` passes. |
| ISS-0002 | CONFIRMED | `transfer/artifacts.py:51-54` `start()` unlinks `art_*`; items are in the in-memory `_items`. |
| ISS-0003 | CONFIRMED | key `request_id:spec_id` (`manager.py` `run`); `Task.mark_retrying` clears `result`, `error`, `dispatched_at` (`models.py:644-652`); `retry()` and the backoff path reuse the same row (`test_T5/T6`, `test_retry_idempotency_recovery.py`). Side effect: a resent attempt looks undispatched to recovery. |
| ISS-0004 | CONFIRMED | `wc -l`: orchestrator 1710, manager 1497, goal_decomposer 1359, capability_router 985, dag_scheduler 848. |
| ISS-0005 | RESOLVED (audit gap closed), see F18-F24 | scheduler read in full, misfire arithmetic exercised (`d_sched.py`). |
| ISS-0007 | PARTIAL | the three fields ARE lost (`requires_confirmation True->False`, `confirmation_reason 'why'->''`, `retryable False->True`); but `retry_count` IS serialized, so the "defaults to 0" only applies to dicts without the key (default 3 survives: `default retry_count 3 -> after roundtrip 3`); `type` is not coerced (a `str` stays a `str`) and `from_dict` without `type` raises `KeyError`. No production caller (F28); `retryable` is re-read from the manifest in `run()` (`manifest_retryable`), so only manifest-less built-ins would flip to retryable. |
| ISS-0016 | CONFIRMED, in-memory store only | F3. |
| ISS-0029 | PARTIAL | F7: has a caller, is a no-op. |
| ISS-0017, ISS-0018 | not my module; F10 shows the backend side of ISS-0018 (a re-send is possible after a timeout) | device side not re-checked. |

## 5. Bypass attempts on confirmation, taint and `ref_denied`

Run through `PlanVerifier` and `DAGScheduler` with fakes (`b_adversarial.py`):

| Attempt | Result |
|---|---|
| `$ref` with no `depends_on` | Verifier: issue. Scheduler (refs on): dependency added (`_with_implied_dependencies`), runs in order, parameter marked tainted. |
| `$ref` with references off | Verifier issue; scheduler fails the task `references_disabled`. |
| `$ref` into `shell.exec`, `chat.reply`, `transfer.send`, `device_id` | refused by the verifier (`ref_denied`). |
| Id lookalikes (fullwidth `ｔask_1`), trailing space, duplicate ids | lookalike/space ids are distinct strings and unknown targets are issues; duplicates refused by verifier and decomposer, and since ISS-0232 by the scheduler too (it used to collapse them silently, F13; overlapping `execute()` calls with one request id are still open). |
| Cycle / self dependency / unknown dependency at the scheduler | cycle and self: `RuntimeError`; unknown: task failed and dependants skipped. |
| Taint chain: tainted producer -> trusted task (`device.info`) -> consumer | consumer's parameter still marked tainted (taint follows the chain). `*` projection also marked. |
| Model-supplied `metadata` (`tainted_inputs`, `file_refs`, `ref_param_types`) | dropped: `_normalize_tasks` never copies `raw["metadata"]`; only the schema-derived `ref_param_types` is set (`goal_decomposer.py:1050`). |
| Schedule + `$ref` | non-reminder: `preflight` denies (`contains_reference`); reminder: not checked (F20, no value flows). |
| Nested/deep refs, camelCase parameter names, non-ASCII pointer digits | F4, F5, F6: all low, none bypasses taint. |

No way was found to make a tainted value skip the fresh approval on the production (database) store. The one route that does skip it is F1 (built-ins through `execute_action`, which are not tainted at all because agents never use `$ref`), and F3 on the in-memory store.

## 6. Not audited

`status_bridge.py`, `state_snapshot.py` internals, the built-in families under `orchestration/builtins/`, `tasks/serialization.py`, the rest of `goal_decomposer.py` prompt rendering and clarification text paths (read only the normalization, retrieval and fallback entry points), `coverage.py`, `output_shapes.py` body (tests only), the device agent side of ISS-0017/0018, the Postgres-only `FOR UPDATE SKIP LOCKED` behaviour (SQLite used), and a live end-to-end `execute_action` run (F1 is shape-reproduced).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial deep audit record | Deep audit second pass |

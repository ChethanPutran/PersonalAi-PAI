# Scheduled Actions

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-010 |
| Title | Schedules: validation, standing consent, firing |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; Verified for validation, consent, misfire and firing; audit now line by line (ISS-0005 closed); defects F2, F18-F24 |
| Created / Updated | 2026-12-11 / 2026-12-16 |
| Version | 1.2 |
| Implementation references | `src/pai/scheduler/scheduler_service.py` (`SchedulerService`, `FireJob`), `validation.py` (`ScheduleValidator`, `ScheduleSpec`, `Preflight`, `SchedulableCapability`), `consent.py` (standing consent), `orchestration/builtins/schedule.py` (`schedule.*` capabilities) |

## 2. Current implementation (from module docstrings, tests listing and class layout)

- `SchedulerService` fires cron, interval and one-shot schedules into `TaskManager`; misfires are handled (`tests/scheduler/test_misfire.py`).
- One validator (`ScheduleValidator`) serves REST, the chat builtin, consent and firing: the capability must exist in the user's live index and be schedulable, the target device must belong to the user and provide it, parameters must satisfy the schema; reasons are returned as field errors.
- A schedule needing approval runs unattended only under a **standing consent**: per schedule, bound to the sha256 of (user, capability, canonical parameters, target device), time-limited (default 30 days, max 90), revocable; editing anything clears it.
- Nobody is present to approve, so `shell.exec` and other pinned/high-risk capabilities cannot be scheduled (`ScheduleValidator.preflight`, per CLAUDE.md). A schedule cannot hold a `$ref` (no plan to read from).

- **Run now** (`POST /api/v1/schedules/{id}/run`, owner only; `SchedulerService.run_now`): one run outside the timetable, `next_fire_at` unchanged. It is still a SCHEDULED run with the same checks as a timed one: capability and device re-resolved, a disconnected device is refused (`device_offline`, nothing queued), a blocked action is `denied` (403, recorded), and an action that needs approval runs only under the schedule's valid standing consent, else `needs_approval` (409, nothing runs, nothing recorded); the route cannot grant consent. One run at a time per schedule (`already_running`). A reminder is shown on its connected device (no push). The outcome is recorded like a timed run; the run's task metadata and the audit event carry `manual: true`, its request id is `schedule:<id>:manual:<time>`. 202 `ManualRunResult` (`outcome`, `request_id`, `task_id`). Tests: `tests/scheduler/test_run_now.py`.

- **Skills** (PAI-ORCH-023): `skill.<skill id>` is a schedulable action whose steps run one after another; `ScheduleValidator.skills` and `SchedulerService.skill_runner` are wired in `app_context`. See [skills](../skills.md) section 9.
- **A device that is away** (ISS-0432): `resolve_for_fire` looks at the connection before the capability index, which lists connected devices only, so the missed-run rules apply instead of "no longer available".

## 3. Implementation status

Implemented. Evidence: `tests/scheduler/` (validation, authorize dry run, firing, misfire, migration, files roots, chat path, e2e) passes in the 2026-12-11 run (part of 730). The firing loop and misfire arithmetic were audited line by line in the deep audit (below).

## 4. Limitations

Audit is no longer shallow (ISS-0005 closed by the deep audit). No design for per-attempt records of firings (a firing creates tasks like any other, so it inherits [execution_records_and_provenance.md](../execution_engine/execution_records_and_provenance.md) when built).

## Deep audit 2026-12-11

Run: `tests/scheduler` passes (part of 730). Read in full: `scheduler_service.py`, `validation.py`, `consent.py`. Misfire arithmetic exercised with `_plan_replay` and `_next_fire_at` on stand-in rows (scripts in [deep_audit_findings.md](../deep_audit_findings.md)).

As built: one loop, a tick every 15 s; `find_due` locks rows (`FOR UPDATE SKIP LOCKED`, a no-op on SQLite) and the whole tick commits once. `catch_up="all"` goes through `_plan_replay` for every due non-one-shot schedule; stale occurrences are counted (truncated at 10 000) and the rest replayed oldest first, 50 per tick. Consent is a sha256 over user, capability, canonical parameters, device; expiry and binding change are checked at fire time.

Findings: interval schedules drift to the tick (70 s fires every 75 s) (F18); fall-back DST fires a daily wall-clock cron twice (F19); reminders skip the 5-field and 60 s rules (burst of 16 reminders per tick with `* * * * * *` + `catch_up=all`) (F20); `_last_undeliverable` never resets (F21); at-least-once firing across a crash, key uses the tick time (F22); `_plan_replay` blocks the loop ~1.5 s after a 400-day outage (F23); a one-shot without consent is disabled for good (F24); built-ins that ask first are reported as needing no consent and then wait 180 s for a dialog and fail (F2).

Full list with reproductions: [deep_audit_findings.md](../deep_audit_findings.md); test mapping: [test_traceability.md](../test_traceability.md).

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-16 | 1.2 | Run now (`POST /schedules/{id}/run`) | The Automations screen's "Run now" (PAI-FE-011) |
| 2026-12-22 | 1.3 | `ScheduleValidator.preflight` answers `approval_required` for a built-in that asks first (shares `TaskManager.confirming_builtins`); test `tests/scheduler/test_validation.py` | ISS-0141 |
| 2026-12-23 | 1.6 | `SchedulerService.notifier`: the user is told how a scheduled skill ended (`QUIET_REPEAT`, 30 minutes) | PAI-ORCH-023 |
| 2026-12-23 | 1.5 | Skills as schedulable actions; an action whose device is away waits for it. Tests: `tests/scheduler/test_skill_schedules.py` | ISS-0432 |
| 2026-12-22 | 1.4 | Interval runs are anchored on the due time (a catch-up skips to the next slot on the cadence); a fixed-hour cron skips the repeated hour at a DST fall-back; `_last_undeliverable` is reset by a run that gets through. Tests: `tests/scheduler/test_misfire.py` | ISS-0143, ISS-0144, ISS-0153 (part) |

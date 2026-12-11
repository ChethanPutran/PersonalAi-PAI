# Scheduled Actions

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-010 |
| Title | Schedules: validation, standing consent, firing |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (audit shallow: see ISS-0005) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Implementation references | `src/pai/scheduler/scheduler_service.py` (`SchedulerService`, `FireJob`), `validation.py` (`ScheduleValidator`, `ScheduleSpec`, `Preflight`, `SchedulableCapability`), `consent.py` (standing consent), `orchestration/builtins/schedule.py` (`schedule.*` capabilities) |

## 2. Current implementation (from module docstrings, tests listing and class layout)

- `SchedulerService` fires cron, interval and one-shot schedules into `TaskManager`; misfires are handled (`tests/scheduler/test_misfire.py`).
- One validator (`ScheduleValidator`) serves REST, the chat builtin, consent and firing: the capability must exist in the user's live index and be schedulable, the target device must belong to the user and provide it, parameters must satisfy the schema; reasons are returned as field errors.
- A schedule needing approval runs unattended only under a **standing consent**: per schedule, bound to the sha256 of (user, capability, canonical parameters, target device), time-limited (default 30 days, max 90), revocable; editing anything clears it.
- Nobody is present to approve, so `shell.exec` and other pinned/high-risk capabilities cannot be scheduled (`ScheduleValidator.preflight`, per CLAUDE.md). A schedule cannot hold a `$ref` (no plan to read from).

## 3. Implementation status

Implemented. Evidence: `tests/scheduler/` (validation, authorize dry run, firing, misfire, migration, files roots, chat path, e2e) passes in the 2026-12-11 run (part of 730). Not audited: the firing loop and misfire arithmetic line by line.

## 4. Limitations

Shallow audit (ISS-0005). No design for per-attempt records of firings (a firing creates tasks like any other, so it inherits [execution_records_and_provenance.md](../execution_engine/execution_records_and_provenance.md) when built).

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

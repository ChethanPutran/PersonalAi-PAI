# Deterministic Plan Checks (planner)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-017 |
| Title | Checks the planner runs on a model's plan, and how it retries |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/planning`) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [task_graph_design.md](task_graph_design.md), [task_references_design.md](task_references_design.md), [dependency_resolution.md](dependency_resolution.md) |
| Implementation references | `src/pai/planning/{coverage,planner,goal_decomposer,artifacts}.py`; PRs #207 and #209 |

## 2. Problem Statement

The local planner model (Qwen3-32B) breaks prompt rules that already exist: one `files.grep` per entry instead of one with `glob`/`max_files`, the phone rule, a notify step, a whole `files.list` passed as `paths`. The prompt and the tool descriptions were read and already say the right thing, so the fix is code that checks the plan, not more prompt text. Each wasted model call costs 20 s or more on this model.

## 3. Goals and Non-Goals

### Goals
- Catch the repeated mistakes deterministically, with a hint that names what works.
- At most one corrective re-plan per class of mistake; then ask the user rather than loop.
- Say plainly what was not done.

### Non-Goals
- Making the model comply; judging plan quality beyond these rules; reading `requires_confirmation` from the plan (it is a seed, always `False`; the gate is decided at run time).

## 4. Current Implementation

All run in `Planner.create_plan` (`planner.py`); a gap triggers one re-plan (`MAX_REPLANS = 2` in total for validation, verifier and coverage corrections together).
- **Notify limit** (`coverage.py`): `CoverageRule.needs_offered` and a narrow `notify` rule; "notify me" is only demanded when a notification capability is offered to this user (`coverage_issues(goal, tasks, offered=None)`). `unmet_requests` lists what the plan cannot do; `_add_reply_notes` appends "Not done: ..." to the closing `chat.reply` (`raw: true`).
- **Device parameters**: `device_param_issues` checks `to_device` / `from_device` name a real device, with a kind check for "to my phone". `missing_device_kind`: if no device of the named kind is connected, the planner returns a question plan (`_ask_device_kind`, `metadata.asked = device_kind`) instead of guessing.
- **Live devices only**: `GoalDecomposer._online_devices` requires a live connection (`DeviceManager.is_connected`), not just a registered device.
- **Redundant listing**: `redundant_listing_issues` flags a repeated `files.list` of the same place.
- **File parameters** (`artifacts.file_reference_problem`): a listing gives one entry at a time (`/entries/N`). Any other reference into a `files.list` for a file or path-like parameter (`/entries`, `/entries/*`, `/details`) now gets a message (`LISTING_AS_FILES`) that says what works: one entry at a time, or ONE `files.grep` with `glob`, `sort`, `max_files`, otherwise written paths. The planner retries once with that text, then asks the user (`chat.ask`, `asked: file_choice`), as it already did for a path taken from text.
- **List parameters**: `/entries/*` of a `files.list` is accepted for `files.read_many` `paths` ([task_references_design.md](task_references_design.md) section 32); the hint message names it. `files_server` 1.1.5 describes it.

## 8. Implementation Status

Implemented and merged (#207), #209 open at the time of writing (file-parameter message, retry, `files_server` 1.1.4).
Not done: the planner's 36 to 46 s latency on this model (ISS-0204); a unit-level check for a closing `chat.reply` whose `answer` claims success with `raw: false` (seen in trace 6faad075, discarded there only because a device question replaced the plan).

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/planning tests/prompts -q`
- `test_plan_checks_trace_194f5523.py` (10): notify limit, device parameters, kind check, question plan, redundant listing, live-connection device list, "Not done" note.
- `test_plan_coverage.py`: one targeted retry then ask for a whole-listing reference; one hint then ask for text paths.
- `test_task_references_files.py`: hint names `files.grep` and `/entries/0`; one entry still accepted.

## 10. Known Limitations and Future Work

- The checks cover the mistakes seen in real traces (194f5523, 6faad075, fdd8b216), not every possible one.
- A check can only reject; if the model repeats the mistake the user is asked and the request waits for them.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Record the planner checks added after traces 194f5523 and 6faad075 |

## 12. References

[task_graph_design.md](task_graph_design.md), [task_references_design.md](task_references_design.md) sections 30 and 31, ISS-0199, ISS-0200, ISS-0207, ISS-0210.

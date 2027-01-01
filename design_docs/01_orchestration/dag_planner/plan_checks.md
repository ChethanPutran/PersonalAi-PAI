# Deterministic Plan Checks (planner)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-017 |
| Title | Checks the planner runs on a model's plan, and how it retries |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/planning`) |
| Created / Updated | 2026-12-11 / 2027-01-02 |
| Version | 1.8 |
| Related | [task_graph_design.md](task_graph_design.md), [task_references_design.md](task_references_design.md), [dependency_resolution.md](dependency_resolution.md) |
| Implementation references | `src/pai/planning/{coverage,planner,goal_decomposer,artifacts,schedule_checks,missing_tools}.py`; PRs #207 and #209 |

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
- **Device parameters**: `device_param_issues` checks `to_device` / `from_device` name a real device, with a kind check for "to my phone" (send/notify wording only, `_SEND_TARGET`: every named target kind is allowed, ISS-0317). `missing_device_kind`: if no device of a kind the goal names is connected and the plan runs any tool step, the planner returns a question plan (`_ask_device_kind`, `metadata.asked = device_kind`) instead of substituting another device. Since 2026-12-15 (ISS-0333, prompt rules DEV-03/DEV-05) the named kinds are the send/notify targets PLUS the places the work happens or is done with (`_WORK_TARGET`: "on/in/at/from/with/using/via/through my|the <kind>", "my <kind>'s ..."), except when the kind word is followed by something the user owns rather than a device doing the work ("my phone number", "phone bill", "charger", "case" ...). `device_param_issues` still uses the send targets only, so "from my server" never makes a server an allowed `to_device`.
- **Destructive targets never invented** (`GoalDecomposer._ungrounded_destructive`, `DESTRUCTIVE_PARAMETERS`; prompt rule ASK-06; ISS-0331): the plan becomes ONE `chat.ask` ("What path should I use for files.copy? (the exact path of the place to copy it to; I will not guess it)") when a target the user never named would be destroyed or misplaced. Table, from the file plugins' own behaviour (`files`, `files_server`, `files_android`): `files.delete` `path` and `files.move` `source` (REMOVED: the exact path must appear in the goal or recent conversation), `files.copy` / `files.move` `destination` and `files.write` `path` (DESTINATION; `files.write` only when the goal has overwrite wording, `overwrite|replace|rewrite|truncate|clobber|wipe`, and never with `append: true`). A DESTINATION is grounded by its exact path, by its own name (a folder "to backup", a new name "as b.txt"), or, when it keeps the source's file name, by a folder the goal names (its path, its name, or a folder word such as "my Downloads" resolved on the user's devices). A `$ref` is always grounded. `files.archive` / `files.extract` are not listed: they refuse an existing destination. A plain "save it to a file" never asks. **A folder that is only the place** (ISS-0521, 2027-01-02): "delete the report in /data/reports" names one path, and deleting that deletes every report. When the goal names the path of a `files.delete` each time after "in", "from", "under" ... and asks for nothing such as "everything" or "all", it asks which file is meant (`planning/places.py`, `is_only_a_place`; scripts use the same rule). "Delete the folder ..." and the user's answer to the question are not affected.
- **A value the user must choose** (`_resolve_parameter_issues`, prompt rule ASK-02; ISS-0332): a parameter whose schema says `askIfUnspecified: true` (an open keyword the parameter schema already accepts; typing it in `manifest_models` / `manifest.schema.json` would change the manifest structure and need a new `schemaVersion`, so it is read as a plain key) that the plan leaves out is a question with its `enum` as options, even when it has a `default` (the default stays the plugin's run-time fallback). A resumed request (`pending_question.resume_goal`) that holds that exact question and an answer naming ONE option fills it, so the same question is not asked twice. Marked today: Android `camera` `camera.capture` `lens` (since 1.0.3).
- **Live devices only**: `GoalDecomposer._online_devices` requires a live connection (`DeviceManager.is_connected`), not just a registered device.
- **Redundant listing**: `redundant_listing_issues` flags a repeated `files.list` of the same place.
- **File parameters** (`artifacts.file_reference_problem`): a listing gives one entry at a time (`/entries/N`). Any other reference into a `files.list` for a file or path-like parameter (`/entries`, `/entries/*`, `/details`) now gets a message (`LISTING_AS_FILES`) that says what works: one entry at a time, or ONE `files.grep` with `glob`, `sort`, `max_files`, otherwise written paths. The planner retries once with that text, then asks the user (`chat.ask`, `asked: file_choice`), as it already did for a path taken from text.
- **List parameters**: `/entries/*` of a `files.list` is accepted for `files.read_many` `paths` ([task_references_design.md](task_references_design.md) section 32); the hint message names it. `files_server` 1.1.5 describes it.

### Reminders on the user's calendar (ISS-0474)

- The prompt's CONTEXT (`goal_decomposition` v1.3.24) gives the user's local weekday, date and time and tomorrow's date beside
  the UTC time (`schedule_checks.local_time_text`; left out when the zone is unknown).
- `schedule_checks.schedule_note` runs on every planned `schedule.create`. It sends the plan back, once per kind of mistake, when
  a one-time `when` is more than 2 minutes in the past (with the next such time on the user's clock), when the goal says
  "tomorrow" and names no other day but `when` is on another date, and when the schedule repeats although neither the goal nor
  the conversation names a repetition. The notes are advice for one more planner call: a repetition the planner insists on is kept,
  and `schedule.create` itself still refuses a past time.
- The wording rules read English; a text with other characters is never judged for a missing repetition.

### No device can work with files (ISS-0477)

- When a plan is finally rejected (after the corrections above) and every issue is either the save-to-file gap or an unavailable
  `files.*` capability, while no `files.*` capability is offered to the user, `Planner._raise_if_files_missing` raises
  `MissingToolsError` (`missing_tools.py`) instead of `Invalid plan: ...`.
- Its message lists each of the user's devices (browser tabs left out) with what stands in the way: Files not installed, turned
  off, device offline, or installed but unusable; the advice is about the device the goal names, when it names one.
- It is a `ValueError`, so other callers are unchanged. Text chat and voice give the message as it is (status `failed`,
  `metadata.error = missing_tools`). The planner span has `files_missing` (device id -> state).
- Any other issue in the same plan, or an unknown list of offered capabilities, keeps the original error. Nothing is installed,
  enabled or re-planned because of it. Only the Files family is covered.

### A reply that says "I can't" with the tool at hand (ISS-0493)

- `false_refusal.refusal_feedback` reads a first plan that is only a `chat.reply`. When it opens with a refusal and capability
  retrieval had confidently picked tools for this request, the planner is asked once more, with those tools named (span attribute
  `refusal_checked`). Always-offered tools and those kept from the last request do not count; a second refusal is accepted.
- Corrections, later stages, recoveries and outline steps are never questioned. The wording rule reads English; with retrieval off
  or not confident nothing is checked.

## 8. Implementation Status

Implemented and merged (#207), #209 open at the time of writing (file-parameter message, retry, `files_server` 1.1.4).
Not done: the planner's 36 to 46 s latency on this model (ISS-0204); a unit-level check for a closing `chat.reply` whose `answer` claims success with `raw: false` (seen in trace 6faad075, discarded there only because a device question replaced the plan).

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/planning tests/prompts -q`
- `test_planning_safety_checks.py`: destructive targets in both directions (invented destination asks; a named path, folder, folder word on the device, new name or `$ref` passes; plain saves never ask), `askIfUnspecified` (asks, keeps a stated value, uses a resumed answer, no loop, unmarked defaults unchanged), named device kinds (asks for "on my phone" / "my server's" with none online; never for "my phone number"; multi-target sends), every live tier goal against the full fleet (no question) and with the phone offline (`b_phone_photo_to_laptop` asks), and the `resource_locks` default.
- `test_plan_checks_trace_194f5523.py` (10): notify limit, device parameters, kind check, question plan, redundant listing, live-connection device list, "Not done" note.
- `test_missing_tools.py`: the message per device, both ways a plan ends there, and the cases that keep the original error (ISS-0477).
- `test_plan_coverage.py`: one targeted retry then ask for a whole-listing reference; one hint then ask for text paths.
- `test_task_references_files.py`: hint names `files.grep` and `/entries/0`; one entry still accepted.

## 10. Known Limitations and Future Work

- The checks cover the mistakes seen in real traces (194f5523, 6faad075, fdd8b216), not every possible one.
- A check can only reject; if the model repeats the mistake the user is asked and the request waits for them.
- `askIfUnspecified` catches a value the plan LEFT OUT; a model that writes the default itself ("lens": "back") without the user saying so is not detected. Only Android `camera.capture` `lens` is marked: `camera.record` `lens` (Android) and the Linux camera's `lens` are follow-ups (each needs a new plugin version).
- Destructive targets: a stage-two or recovery plan that deletes a path found by stage one still asks (the path is in the stage data, not the goal); `notes.delete`/`document.write` targets are ids/names that do not resolve when invented and are not in the table.
- Named device kinds: the wording list is English and fixed; "this phone" or a kind named without a preposition ("phone: take a photo") is not recognised and leaves the router's choice.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-30 | 1.7 | A reply-only "I can't" is sent back once when tools were picked for the request | ISS-0493 |
| 2027-01-02 | 1.8 | A delete asks when the goal names the folder only as the place of a file | ISS-0521 |
| 2026-12-30 | 1.6 | "Notify me when it arrives" is covered by the transfer, which notifies by itself | ISS-0484 |
| 2026-12-30 | 1.5 | A shell step's working folder that is a bare name the user did not say is sent back to the planner | ISS-0483 |
| 2026-12-30 | 1.4 | A device kind that is not connected is also checked on the corrected plan, not only on the first one; a transfer without a source takes the device the goal says the file is on | ISS-0480, ISS-0481 |
| 2026-12-30 | 1.3 | A goal that needs files with no device offering them is answered with which device lacks the Files plugin | ISS-0477 |
| 2026-12-30 | 1.2 | Reminders: local date in the prompt, past time, "tomorrow" and unasked repetition sent back once | ISS-0474 |
| 2026-12-15 | 1.1 | Destructive destinations/overwrite targets, `askIfUnspecified`, named device kinds for any goal (prompt-only rules ASK-06, ASK-02, DEV-03/DEV-05 now checked in code) | ISS-0331, ISS-0332, ISS-0333 |
| 2026-12-11 | 1.0 | Initial document | Record the planner checks added after traces 194f5523 and 6faad075 |

## 12. References

[task_graph_design.md](task_graph_design.md), [task_references_design.md](task_references_design.md) sections 30 and 31, ISS-0199, ISS-0200, ISS-0207, ISS-0210.

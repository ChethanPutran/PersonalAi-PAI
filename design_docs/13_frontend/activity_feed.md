# Activity feed in the chat (what PAI is doing, as it does it)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-014 |
| Title | A coding-agent-style activity feed in the chat: each step as an action, its device, time and what it produced |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-20 |
| Last Updated | 2026-12-20 |
| Version | 1.0 |
| Related Documents | [PAI-FE-013 request timing](request_timing.md), [PAI-COM-008 SSE streaming](../04_communication/sse_streaming.md), [PAI-ORCH-035 goal checks](../01_orchestration/dag_planner/goal_checks.md) |
| Related ADRs | none |
| Implementation References | `src/pai/planning/step_summary.py` (`summarize_output`), `src/pai/planning/dag_models.py` (`DagTaskFinishedEvent.summary`), `src/pai/planning/dag_scheduler.py`, `src/pai/api/routes/chat.py` (`StreamStepFrame.summary`), `prompts/planning/goal_decomposition/v1.3.21.j2`, `src/pai/api/user/chat.html` (`stepsBox`), `frontend/lib/chat/request_progress.dart`, `frontend/lib/ui/chat/chat_quiet.dart` (`QuietPlanCard`), `frontend/lib/ui/chat/chat_screen.dart` (`_ProgressRows`) |

## 2. Problem Statement

While a request ran, the user mostly saw one status line ("Understanding your request…", "Running 2 tool task(s)…",
"Composing reply…") and learnt what happened only from the final reply. The web chat folded the steps behind a
collapsed header and named them by capability id ("Running files.list"); the HUD app showed one line with the steps in
a sheet; only the quiet card listed them, by the planner's noun label ("Newest download"). Nothing said what a step
found. A coding agent shows each tool call as it happens and a one-line result under it; the owner asked for the same.

## 3. Goals and Non-Goals

### Goals
- Every surface (web, app quiet and HUD, phone and desktop) shows the steps as they are planned and run, open by
  default: an action ("Finding the newest download"), the device, the time, and under a finished step what it produced
  ("⎿ 12 entries", "⎿ wrote 2.1 KB", "⎿ nothing found").
- No extra model call and no measurable planning cost (owner decision 2026-12-20: steps and results only, no
  model-written narration).
- Nothing from a step's output TEXT reaches the feed.

### Non-Goals
- A model-written intent sentence before acting, or notes between steps (rejected: latency; options offered to the owner).
- Showing outputs themselves (that is the reply's job, through the guarded reply path).

## 4. Current Implementation

See section 2. Frames: `status` {stage, message}, `plan` {steps: task_id, title, device}, `step` {state, title,
device, duration_ms}.

## 5. Proposed Design

### Result line (server)
`planning/step_summary.summarize_output(output)` reads the output's SHAPE: an `ok: false` report, an effect
(`bytes_written`, `written`, `notes_changed`, `created`/`saved`/`sent`/`deleted`/`updated`), the first result list
(`N <field name>`, singular for 1, "N of M" with `matched`), a content text (`N lines` / `N characters`), "nothing
found" for an empty list or text, "(cut short)" for `truncated`. The field lists are the outcome check's, so "nothing
found" here and `done_empty` there agree. A field name is shown only if it matches `[a-z][a-z_]{0,23}`, otherwise
"items"; the line is at most 60 characters. `DAGScheduler` puts it on `dag.task_finished` (`summary`) for a step that
completed; `POST /chat/stream` passes it on finished `step` frames (re-capped; never on running frames).

### Step names (prompt `goal_decomposition` v1.3.21)
OUTPUT FORMAT: `"name" is shown while the step runs: an -ing verb and its target ("Listing files in Downloads").` The
eight example names follow that style. Wording only; the prompt stays inside the core-size budget test.

### What the chat stream leaves out (ISS-0559)

A step that runs once per item is one line (its rounds are not separate lines; its summary says "3 times"). A script that
goes on after `more(...)` or a failure does not list its steps beforehand, and a call whose result it reuses is neither
started again nor listed.

### Clients
- Web `stepsBox`: `<details open>`; `plan` frames add pending lines (◦); a step line is its title · device and time;
  failures read "Failed: <title> — <error>"; "⎿ <summary>" under a finished step; "Plan ready" / "Running N tool
  tasks" only change the header once steps are listed.
- App `RequestProgress`: `ProgressEntry.summary`; the same two status lines only move the title once steps exist.
  Quiet card: the result line under the step text. HUD: `_ProgressRows` lists the steps inline under the status line,
  live and on finished messages (the Details sheet shows all lines).

### Security and Reliability
The output's text, file names, page text and device messages never reach the feed: only numbers and plain field names.
A step's error was already shown (300 characters, as before). Step titles are planner text, as before.

## 6. Design Alternatives

| Option | Verdict |
|---|---|
| Model-written narration (one intent sentence, or a note after each step) | Offered; owner chose steps + results only (latency) |
| Summary from the declared `outputSchema` | Not needed for counts; the scheduler does not hold schemas; shape works for undeclared outputs too |
| Show the first item names ("report.pdf, logs.txt…") | Rejected: output text is untrusted and could carry instructions or private data into a status line |

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | `summarize_output` + event + frame | Done | `step_summary.py`, `dag_scheduler.py`, `chat.py` |
| 2 | Prompt v1.3.21 step names | Done | `prompts/planning/goal_decomposition` |
| 3 | Web feed | Done | `chat.html` |
| 4 | App quiet + HUD | Done | `frontend/lib/ui/chat` |

## 8. Implementation Status

Implemented 2026-12-20 (branch `perf/fast-planning`). Not yet seen on a live stack or a real phone.

## 9. Testing and Validation

- `tests/planning/test_step_summary.py` (every shape, no output text, unsafe field names, bound),
  `tests/planning/test_dag_plan_events.py::test_a_finished_step_carries_its_result_line_and_a_failed_one_none`,
  `tests/chat/test_chat_streaming.py::test_a_finished_step_frame_carries_its_result_line_and_a_running_one_does_not`.
- `tests/server/test_web_chat_timings.py::test_the_feed_lists_the_plan_then_says_what_each_step_did_and_produced`
  (the page's own code in Node).
- `tests/prompts/test_goal_decomposition_step_names.py`; the shrink budget test.
- `frontend/test/chat/plan_card_test.dart` (result line on the quiet card, phone and desktop; model rules).
- Live planner suite with v1.3.21 (2026-12-20, deepseek-v4-flash, reasoning none): 32/32 checks, median 2.1 s, p90 3.7 s (v1.3.20: 32/32, 2.3 to 2.4 s). Real step names: "Listing files in /tmp/pai", "Reading /tmp/pai/a.txt", "Saving translations to /tmp/pai/out.txt", "Scheduling daily water reminder".

## 10. Known Limitations and Future Work

- A step whose output has no list, effect or text (a single reading such as a temperature) gets no result line.
- Older messages loaded from history have no feed (frames are not stored).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-20 | 1.0 | Initial design and implementation | Owner: "say what it is doing, like Claude Code" |
| 2027-01-02 | 1.1 | A loop is one line; steps reused by a script that goes on are not listed (ISS-0559) | 13 lines for 3 files |

## 12. References

- [PAI-FE-013](request_timing.md) (the times on each line).

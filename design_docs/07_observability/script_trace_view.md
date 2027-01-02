# Script View in Traces (a script like in a debugger)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-014 |
| Title | Admin Traces "Script": the lines of a script that run now, and the values each call got |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/planning/script/test_script_trace_view.py`, `tests/admin/js/trace_script_model.test.mjs`, headless Chromium in both looks, a finished run and a live one) |
| Created / Updated | 2027-01-02 / 2027-01-02 |
| Version | 1.0 |
| Related | [trace_overview.md](trace_overview.md) (PAI-OBS-009), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md) (PAI-OBS-004), [script_compiler.md](../01_orchestration/dag_planner/script_compiler.md) (PAI-ORCH-044) |
| Implementation references | `src/pai/planning/script/trace_view.py`, `ScriptRunner.for_trace`, `DAGScheduler.execute` (`run_scripted`, `_round_view`), `passed_values_view` in `src/pai/observability/views.py`, `src/pai/api/admin/static/js/trace_script_model.js`, `js/views/trace_script.js`, `js/views/traces.js`, `css/traces.css` |

## 2. Problem Statement

PAI plans a request as a short Python script (PAI-ORCH-042). A trace held the text of the script and, in other places, the steps it was compiled to.
Nothing said which line a step belongs to, so a person had to match `c3#1` with a line by hand, could not see which lines run at the same time, and
could not see the values a call got: the steps showed `$computed` where the script works something out.

## 3. Goals and Non-Goals

### Goals

- See the script with the lines that run now lit, several at once when steps run side by side, while the request runs.
- Point at a call and see what it was given, how the script writes each value, which line the value comes from, and what the call gave back.
- The same for a run that is over, and its order again at a speed a person can follow: most steps take less than a second.
- Nothing more private is stored than the setting `tracing.tool_results` allows.

### Non-Goals

- Stopping, stepping or changing a script. The view reads a trace.
- Lighting lines without a tool call (`for`, `if`, a sum). PAI works the script out again from the top before each step (PAI-ORCH-044, 6), which takes
  no time a person could see, so there is no "current line" between two calls.
- The app and the web chat. They show steps, not code.

## 4. Current Implementation

### 4.1 What the trace holds

| Span | Attribute | When | What |
|---|---|---|---|
| `dag.execute` | `script` | when the run starts | `lines` (one by one, because a trace cuts long texts) and `calls`: `id` (the id of the step), `tool`, `name`, `line`, `last_line`, `column`, `end_column`, `earlier` |
| `dag.execute` | `reused` | when it ends | Steps of a resumed plan whose results were taken over |
| `script.prepare:<step>` | `inputs`, `values` | before the step starts | Where each worked-out value comes from, its kind and size; with `tool_results: full` also the value |
| `script.prepare:<step>` | `rounds` | before a loop starts | The same for each round, or why a round cannot be made (`needs`, `problem`) |
| `script.prepare:<step>` | `needs` | the step is skipped | The step whose result it lacks |

- Places are worked out from the parsed script when a plan starts (`script_view`). Nothing is added to `ScriptCall`, so stored plans are as before.
- `earlier` marks a call that stands for a result of the script before it (PAI-ORCH-044, 7).
- Every way a script can run goes through `DAGScheduler.execute`, so a resumed plan, a later stage, a repair and a scheduled script have it too.

### 4.2 Values

A value a script works out comes from the results of earlier steps. It is kept only where those results are kept as well: with `tracing.tool_results:
full`, which is refused in production. A parameter the manifest calls sensitive stays hidden in every mode, secrets are blanked, and a text is cut
after 1000 characters (the step it came from has all of it). In the other modes the view says from which line a value comes, its kind and its size, and
that the trace does not keep it. What the script writes literally (`"ERROR"`, a folder) was in the trace before and is shown in every mode.

### 4.3 The page

- **Model** (`trace_script_model.js`, no DOM): `buildScripts(events)` gives one script per `dag.execute`, `callsAt(script, time)` the state of each call
  at a time, or now. States: not yet, running, waiting for approval, done, failed, denied, cancelled, skipped, not needed, earlier result, not run. How a
  tool call ended is taken from the Overview (`buildOverview`), so both tabs say the same.
- **Lines**: a line has the state of its calls; if they differ, the one a person has to see first (waiting, running, failed, ...). A call over several
  lines lights all of them. State is a sign and a word as well as a colour. Above the script one sentence says what runs ("line 3 ..., line 6 ...").
- **Card**: opens on pointing at a call or reaching it with Tab, stays after a click, closes with Escape. In a loop it lists the rounds.
- **Replay**: the times at which something changed are the steps of a slider. A replay shows at each of them what a live view showed (a test compares
  the two).
- **Several scripts** of one request (written again after a failure, a later stage) are picked above the script; the newest is shown.
- **No script**: the page says why: answered directly, planned as JSON and for what reason, still being written, or a trace from before this version,
  of which only the text can be shown.

### 4.4 Live refresh

The open trace was loaded again 300 ms after the LAST event, so a request that writes events all the time was not refreshed until it paused. Now it is
loaded at most every 300 ms while events come, one load at a time, less often when a load takes long. This holds for every tab.

## 8. Implementation Status

| Component | Status | Evidence |
|---|---|---|
| Places of calls, values, rounds in the trace | Implemented | `tests/planning/script/test_script_trace_view.py` |
| Model of the page | Implemented | `tests/admin/js/trace_script_model.test.mjs` on a recorded run (`fixtures/script_trace.json`) |
| Page, card, replay, live | Implemented | Headless Chromium, both looks: finished run, run with a failed round and an open approval, a run that arrived live |

## 9. Testing and Validation

```bash
.venv/bin/python -m pytest tests/planning/script/test_script_trace_view.py -q
node --test tests/admin/js/trace_script_model.test.mjs
```

The fixture is what PAI wrote for a script with two steps side by side, a loop, a call that was not needed and a written file. When the attributes of
4.1 change, record it again and adapt the model.

## 10. Known Limitations and Future Work

- With `tool_results: hidden` (the default and production) the card shows no worked-out values and no results, only where they come from.
- A secret that is blanked inside a line moves the text behind it. A call that no longer stands where the trace says is not underlined; its card opens
  from the note at the end of the line.
- A card shows at most 50 rounds of a loop; the Overview has all of them.
- The result of a step a resumed plan took over is not shown: it is in the trace of the request that ran it.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2027-01-02 | 1.0 | Initial document, as built | The owner asked for the script in Traces like in a debugger |

## 12. References

[trace_overview.md](trace_overview.md), [execution_trace.md](execution_trace.md), [script_plans.md](../01_orchestration/dag_planner/script_plans.md) (PAI-ORCH-042)

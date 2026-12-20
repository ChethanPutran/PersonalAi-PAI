# Request timing in the chat progress (app and web)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-013 |
| Title | How long each stage and step took, and the request's total, in the chat progress list (app and web) |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-20 |
| Last Updated | 2026-12-20 |
| Version | 1.0 |
| Related Documents | [PAI-COM-008 SSE streaming](../04_communication/sse_streaming.md), [PAI-LLM-012](../10_llm_and_voice/fast_planning_defaults.md) |
| Related ADRs | none |
| Implementation References | `src/pai/api/routes/chat.py` (`ChatResponse.elapsed_ms`, `StreamStepFrame.elapsed_ms`, `_elapsed_ms`), `frontend/lib/chat/chat_stream.dart`, `frontend/lib/chat/request_progress.dart` (`progressDurationLabel`, `total`), `frontend/lib/ui/chat/chat_quiet.dart`, `frontend/lib/ui/chat/chat_screen.dart` (`_ProgressSheet`), `src/pai/api/user/chat.html` (`secs`, `stepsBox`) |

## 2. Problem Statement

The chat progress list ("Understanding your request…", each tool step, "Writing the reply") showed no times, except a
tool step's run time on the desktop app. Neither the user nor the owner could see where a slow request spent its time.

## 3. Goals and Non-Goals

### Goals
- Every finished line shows how long it took, in seconds, on the phone app, the desktop app and the web chat, in both
  looks; the header shows the total ("Done · 2 steps · 4.2 s").
- Times are the server's, so a slow network does not inflate them.

### Non-Goals
- A live ticking timer on the running line. Times for requests loaded from history (only live requests have frames).

## 4. Current Implementation

`POST /chat/stream` sent `status` {stage, message} and `step` {..., duration_ms (on finish)}; `done` was the
`ChatResponse`. The quiet card showed `duration_ms` on desktop and the device name on a phone; the HUD sheet and the web
showed text only.

## 5. Proposed Design

### Data Models and Contracts
- `status` and `step` frames carry `elapsed_ms`: milliseconds since the route received the request
  (`time.monotonic()`), stamped when the frame is queued.
- `ChatResponse.elapsed_ms` (so `done` and plain `POST /chat`): the total. An Idempotency-Key replay returns the first
  run's time.
- Older servers send none of these: clients then show no times (and the old title).

### Client rule (app `RequestProgress`, web `stepsBox`)
- A stage line lasts from its own `elapsed_ms` to the next frame's (`status` or a step starting) or to the total.
- A step shows its own `duration_ms`; without one, end `elapsed_ms` minus start `elapsed_ms`.
- Title: `Done · N steps · <total>`. Format: under 10 s one decimal ("0.8 s"), under a minute whole seconds, then
  minutes (`progressDurationLabel`, web `secs`).
- App quiet look: the label right of a finished line is its time; on a phone "device · time". HUD sheet: a time column.

## 6. Design Alternatives

Client clocks (time between received frames) were rejected: network and SSE buffering would be counted as work.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Server stamps | Done | `api/routes/chat.py` |
| 2 | App model, parser, both looks | Done | `frontend/lib/chat`, `frontend/lib/ui/chat` |
| 3 | Web chat | Done | `api/user/chat.html` |

## 8. Implementation Status

Implemented 2026-12-20 (branch `perf/fast-planning`).

## 9. Testing and Validation

- `tests/chat/test_chat_streaming.py`: frames carry increasing `elapsed_ms`, the planning line's span, `done` total;
  `POST /chat` total.
- `tests/server/test_web_chat_timings.py`: the page's own `stepsBox` run in Node on a fake DOM (stage, step, total).
- `frontend/test/chat/request_progress_test.dart`: parsing, stage/step durations, planned step ends the stage line,
  no times from an older server; `plan_card_test.dart`: phone label "device · time".

## 10. Known Limitations and Future Work

- Messages reloaded from history show no times (frames are not stored).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-20 | 1.0 | Initial design and implementation | Owner request with the fast planning work |

## 12. References

- [PAI-COM-008](../04_communication/sse_streaming.md) (the SSE event list).

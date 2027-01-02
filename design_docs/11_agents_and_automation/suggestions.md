# Suggestions and Event Rules (PAI acts first)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-AGT-008 |
| Title | From an event to a suggestion, and later to an action the user approved in advance |
| Module | [11 Agents and automation](README.md) |
| Status | Approved for A1, A2 |
| Implementation status | Partial: A1 and A2 built (server, web, app); the real-device watch test, A3 and A4 remain |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.2 |
| Related | [assistant_direction.md](../01_orchestration/assistant_direction.md) (PAI-ORCH-040: this is its stage 4), [watchers.md](watchers.md) (PAI-AGT-004), [situation.md](../05_memory_and_context/situation.md) (PAI-MEM-013), [skills.md](../01_orchestration/skills.md) (PAI-ORCH-023), [notifications.md](../04_communication/notifications.md) (PAI-COM-007) |
| Implementation references | Built: `pai/suggestions/`, `api/routes/suggestions.py`, `api/user/suggestions.js`. Existing: `notifications/recorder.py` (`RecordingNotifier`), `notifications/feed.py`, `scheduler/validation.py` (`ScheduleValidator.preflight`), `scheduler/consent.py`. New (proposed): `pai/suggestions/` |

## 2. Problem Statement

PAI tells the user that something happened and stops there. "Training failed" arrives on the phone; the user then has to type what any
assistant would offer: "look at the log and tell me why". Disk figures and interrupted requests are known to PAI and reach nobody but
admins.

## 3. Goals and Non-Goals

### Goals

- A-G1. An event that calls for something comes with one useful offer.
- A-G2. Accepting it is one tap and starts an ordinary request with the ordinary approvals.
- A-G3. PAI is quiet by default, and gets quieter when it is not wanted.
- A-G4. The user can approve one exact action for one exact event in advance.

### Non-Goals

- A model that watches events.
- Offers of the kind "you may also like".
- Rules made from chat text, or by PAI itself.

## 4. Fixed Decisions

| # | Decision | Reason |
|---|---|---|
| A1 | Code picks the event and the offer from a fixed list. The first version uses no model | Events contain untrusted text; nothing may choose a tool from it |
| A2 | An offer is a request text that the user sees in full before accepting | They approve what they read |
| A3 | Every acting step of an accepted offer asks. No remembered approval answers for it | The text contains names that others may have written |
| A4 | Off by default. Only the user raises a level; PAI may only lower it | Trust is given, not taken |
| A5 | "Act" uses the schedule machinery: same checks, same standing consent, same origin | One way to run unattended, not two |
| A6 | A rule is made only by a signed-in request from the app or web page, never through chat | As for schedule consent |

## 5. Proposed Design

### 5.1 Flow

```
watch / transfer / schedule notice ─┐
device resources, device back ──────┼─► SuggestionRules (code) ─► limits, level ─► stored ─► feed, push, chat
                                    ┘                                                          │ Accept
                                                                                               ▼
                                                         ordinary request (acting steps ask) ◄─┘
```

### 5.2 Levels, per user and kind

| Level | What happens |
|---|---|
| `off` (default) | As today: watches, transfers and schedules still notify |
| `tell` | Also tells about the new kinds: disk nearly full, work that waits |
| `suggest` | Adds the offer |
| `act` | Runs the user's rule for it (5.6), then reports |

### 5.3 Kinds and offers

| Kind | Comes from | Offer (request text) |
|---|---|---|
| `job_failed` | `RecordingNotifier`, type `watch`, event `error` | "Look at the log of the watched job "{name}" on {device} and tell me why it failed. Change nothing." |
| `job_stuck` | the same, event `stalled` | "Check whether the watched job "{name}" on {device} is still working. Change nothing." |
| `schedule_failed` | type `schedule`, event `failed`. Today only a scheduled **skill** sends it (`_tell_skill_ended`); phase A3 adds it for the other schedules | "Explain why the scheduled action "{title}" failed. Change nothing." |
| `transfer_failed` | type `transfer` | "Send the file "{file}" from {device} to {target} again." |
| `disk_full` | `DEVICE_RESOURCES`, above `disk_pct` in two reports in a row | "Show the largest files and folders in the allowed folders on {device}. Delete nothing." |
| `work_waiting` | `DEVICE_CONNECTED` with an interrupted or failed plan for that device in the last 24 h | "Continue the request from {time} that stopped when {device} went away." (the existing resume, not a new plan) |

Names are cut to 60 characters, stripped of line breaks, quotes and boundary tokens. No text of a log, error or result is ever part of an offer.
A kind is offered only if the user has a tool for it: no log path in the watch means no `job_failed` offer, only the notice.

### 5.4 Model and store

```python
class SuggestionState(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"   # the cause went away: the job moves again


class Suggestion(BaseModel):
    id: str
    user_id: str
    kind: SuggestionKind
    subject_type: SubjectType
    subject_id: str
    title: str                # what happened, fixed phrase
    request_text: str         # what will be asked for, shown in full
    state: SuggestionState
    created_at: datetime
    expires_at: datetime
    request_id: str | None    # the request that accepting it started
```

Tables `suggestions` (kept 30 days) and `suggestion_levels` (user, kind, level, changed_at, changed_by `user` or `pai`).

### 5.5 Limits

| Setting (`suggestions.*`, reload group `suggestions`) | Default |
|---|---|
| `enabled` | `false` |
| `act_enabled` | `false` |
| `max_per_day` | 5 offers per user; more become plain notices |
| `repeat_hours` | 24: same kind and subject only once |
| `expire_hours` | 24 |
| `dismissals_to_quiet` | 3 in a row: the kind drops to `tell`, and PAI says so once |
| `disk_pct` | 90 |

Quiet hours are per user (off by default, in the user's time zone). During them an entry goes to the feed without a push. An approval that a
running request waits for is never held back.

### 5.6 Event rules (level `act`)

A rule is "when *this* happens to *this thing*, run *this*". For example: when "nightly training" finishes, run my skill *archive results*.

```python
class EventRule(BaseModel):
    id: str
    user_id: str
    kind: SuggestionKind | Literal["job_finished"]
    subject_id: str                 # one watch, schedule or device; never "any"
    capability: str                 # a fixed call, or "skill.<id>"
    parameters: dict[str, Any]      # fixed values; no placeholders from the event
    target_device_id: str | None
    consent_binding_hash: str       # scheduler/consent.py, plus kind and subject
    consent_expires_at: datetime    # 30 days, at most 90
    enabled: bool
```

- **Checked like a schedule.** `ScheduleValidator.preflight` when it is made and again each time. What cannot be scheduled cannot be a rule:
  `shell.exec`, `process.kill`, `docker.restart` and the other bound actions, sending at a connected service, an admin's "ask each time".
- **Run like a schedule.** Origin `SCHEDULED`, the same task path, audit and report in the feed.
- **Nothing from the event enters the call.** The event only starts it.
- **Loops.** An event caused by a run of a rule starts no rule. At most 3 runs per rule per day, 10 minutes apart. Two failures in a row switch it off
  and tell the user.
- **Changes end the consent.** Another value, device, subject or skill text needs a new approval.

### 5.7 Routes and screens

| Route (owner only) | Use |
|---|---|
| `GET /suggestions`, `POST /suggestions/{id}/accept`, `POST /suggestions/{id}/dismiss` | Offers. `accept` takes no text; it is refused (409) when the offer is not open |
| `GET/PUT /suggestions/levels` | Levels and quiet hours |
| `GET/POST/PUT/DELETE /suggestions/rules` | Event rules (A4 only) |

- App: the notification card gets *Do it* and *Not now*, with the request text above them. Settings has one row per kind.
- Web: the same in the chat and in Settings. Both looks.
- Accepting opens the chat, where the request runs like any typed one.

`accept` starts the request with origin `USER_DIRECT` and `context["suggestion_id"]`. The planner gets the text as the goal; every acting step is marked
tainted (`tainted_inputs: ["suggestion"]`), which switches off remembered and advance approvals.

## 6. Security

| Risk | Rule | Test |
|---|---|---|
| A log line writes the offer | A1, 5.3: only names, cleaned | A hostile matched line and a hostile job name |
| An old approval lets an offer act silently | A3 | `files.copy` (MEDIUM) with an "always" grant still asks |
| Accepting twice runs twice | One state change in the database decides | Two accepts at the same time |
| Someone else's offer | Not found | Two users, every route |
| Something made a rule by talking to PAI | A6: no capability creates, accepts or changes anything here | A test fails if a capability named `suggestion.*` or `rule.*` appears |
| A rule does more than was approved | Binding hash; checked at every run | Each bound field changed once |
| Endless loop | 5.6 | A rule whose action triggers its own event |
| Flood of notices | 5.5 | 100 events in a minute |

Phase A4 needs a written security review of this section before its switch may be offered.

## 7. Testing and Validation

- Pure tests for rules, limits, quiet hours and time zones; route tests for owner and state; both looks in the app.
- **End to end with a real watch:** a script that fails on purpose, on a real device. The offer arrives, is accepted, and the answer names the cause.
- **Use, not only function.** After two weeks of `suggest` for the owner's own account: how many offers were accepted, dismissed, ignored.

**Decision rules.** A kind stays only if at least one in three offers is accepted. A4 starts only after A2 ran for two weeks without an action that
missed an approval.

## 8. Implementation Plan

| Phase | Work | Depends on | Done when |
|---|---|---|---|
| A1 | `pai/suggestions/`: kinds, levels, limits, store, `tell`; settings page | | `disk_full` and `work_waiting` reach the feed; with everything off, the feed is as before |
| A2 | Offers for `job_failed`, `job_stuck`, `disk_full`; accept and dismiss in app and web | A1; PAI-ORCH-039 phase 1, so that accepted requests recover from a wrong value | Section 6 tests; the end-to-end watch test |
| A3 | The other kinds; read the numbers; drop kinds nobody accepts. Optional: a small model words the title better, never the request text | A2, two weeks | Numbers written here |
| A4 | Event rules | A3, security review | Every row of section 6; switch stays off by default |

One pull request per phase. **Rollback:** `enabled` and `act_enabled`. Open offers then expire and rules do not run.

## 9. Open Decisions

| Question | Recommendation |
|---|---|
| Speak an offer aloud in a voice session? | Not in these phases |
| Offers based on lessons ("this failed the same way last week")? | After PAI-MEM-014 phase R2, as an extra line in the notice |
| Event rules or a "when" for schedules in the interface? | Show both on the Schedules page; people think of one list |

## 10. Design Alternatives

| Alternative | Decision |
|---|---|
| A model reads all events and decides | Rejected (A1): cost, and a log line could order something |
| PAI starts the request itself and only asks for approvals | Rejected: questions the user never started, at any hour |
| A new runner for rules | Rejected (A5) |
| Use admin alerts for this | Rejected: they are for the operator, and about all users |

## 11. Known Limitations

- PAI only knows what watches, transfers, schedules and devices report.
- An offer is general. "Look at the log" does not know yet that the disk was full; the request finds that out.

## 12. Build design (checked against the code, 2027-01-02)

Where this section and an earlier one differ, this section is the newer one. It changes no fixed decision.

### Corrections to the draft

| Draft says | The code today | What to build |
|---|---|---|
| Interrupted requests and device events reach nobody but admins (2, 5.2 `tell`) | The user's notification feed already records finished and failed requests, approvals needed, devices offline and online and failed plugin installs (`notifications/recorder.py`) | `tell` adds only what is missing: disk nearly full, and "work that waits" when a device returns. An offer is attached to the feed entry that exists, never a second entry |
| Events come from several notifiers | `RecordingNotifier.notify` is the one place watches, agents, transfers and schedules pass through | `SuggestionRules` subscribes there and on the `DEVICE_RESOURCES` event. It reads `data["type"]` and `data["event"]`, never title or body |
| A rule's consent uses `scheduler/consent.py` plus kind and subject | `binding_hash(user_id, capability, parameters, target_device_id)` has no room for them | A separate `rule_binding_hash` that calls the same canonical form. `binding_hash` does not change: that would revoke every schedule's consent |
| Acting steps of an accepted offer are tainted `["suggestion"]` | `planning/staging.py` `taint_stage` marks every non-chat task for stage results | One function with the reason as a parameter, used by both, for JSON and script plans |

### Data

`suggestions`, `suggestion_levels` (A1) and `event_rules` (A4) join user deletion; backups take them by themselves. A suggestion keeps a job or file name, not chat text; its `request_id` is cleared when that chat is deleted (`session_purge.py`).

### Work items

| Phase | Pull requests |
|---|---|
| A1 | (a) store, levels, limits, quiet hours (pure rules tested alone). (b) the two new kinds, routes, settings screens |
| A2 | (a) offers, accept and dismiss routes, taint. (b) app and web cards, both looks. (c) the end-to-end watch test on a real device: needs the owner's device |
| A3 | The other kinds; numbers |
| A4 | Security review pull request first; then rules |

A2's end-to-end test and A3's two weeks of use cannot be done unattended.

### Built (2027-01-02)

- **No accept route.** An offer is taken by sending `suggestion_id` to `POST /chat` or `/chat/stream`: the server claims the offer once, replaces the message with the stored text, drops attachments and edits, and answers 409 when it is not open. It is then an ordinary request, so streaming, approvals and deletion need nothing new.
- The mark is set in `TaskManager.run` (`tainted_inputs: ["suggestion"]` on every non-chat step), the one place JSON plans, scripts, retries and later stages all pass. An offer never answers a pending `chat.ask` question.
- **Screens.** Offers are cards above the chat box (web and app, both looks), not buttons inside the notification entry: the HUD look has no notifications page, and one place serves both. A `suggestion` entry in the quiet look's list opens the chat. Levels and quiet hours are a Settings section on both.
- `job_failed` is offered only when the watch has a log. `suggestions.enabled` is reloadable and off; the notification feed must be on.
- Proven by `tests/server/test_suggestions.py`, `tests/consent/test_builtin_confirmation.py` (an accepted offer asks despite a grant or pre-approval), `tests/server/test_web_suggestions.py` and `tests/admin/js/web_suggestions.test.mjs`; app: `frontend/test/suggestions/suggestions_test.dart`.
- Not done: the end-to-end watch test on a real device (needs the owner's device); A3; A4.

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First design |
| 1.1 | 2027-01-02 | Build design added after checking the draft against the code |
| 1.2 | 2027-01-02 | A1 and A2 built on the server and web |

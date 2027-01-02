# Repair Lessons and Known Names (learn from what went wrong)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-014 |
| Title | Remember what repaired a step, and what the user means by a name |
| Module | [05 Memory and context](README.md) |
| Status | Approved |
| Implementation status | R1 measured 2027-01-02 ([plan_lessons.md](plan_lessons.md)); R2, R3 and R4 built 2027-01-02 (learning off by default) |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.4 |
| Related | [assistant_direction.md](../01_orchestration/assistant_direction.md) (PAI-ORCH-040: this is its stage 3), [plan_lessons.md](plan_lessons.md) (PAI-MEM-009), [memory_provenance.md](memory_provenance.md) (PAI-MEM-012), [memory_safety_guard.md](memory_safety_guard.md) (PAI-MEM-003), [intelligent_executor.md](../01_orchestration/execution_engine/intelligent_executor.md) (PAI-ORCH-039) |
| Implementation references | Existing: `planning/lessons.py`, `memory/procedural.py`, `memory/manager.py`, `memory/session_forget.py`. New (proposed): `memory/repair_lessons.py`, `memory/known_names.py`, `api/routes/learned.py` |

## 2. Problem Statement

PAI repeats mistakes it has already solved. Today "the web container" fails, is looked up and becomes `web-1`; tomorrow the same request
fails and is looked up again. `plan_lessons` keeps the *kind* of a planning mistake, but it is off, was never measured with a real model, and
knows nothing about which look helped.

## 3. Goals and Non-Goals

### Goals

- L-G1. A step that failed and was repaired is planned right the next time.
- L-G2. PAI learns what the user calls things, after asking.
- L-G3. The user can see and delete everything PAI has learned.

### Non-Goals

- Training or tuning a model.
- Learning from one user for another.
- Learning permissions. A result never makes PAI ask less.

## 4. Fixed Decisions

| # | Decision | Reason |
|---|---|---|
| L1 | A lesson holds ids and codes only: capability, parameter name, failure class, capabilities that helped | Nothing a tool, file or model wrote can enter memory this way |
| L2 | A **value** (`web-1`) is stored only after the user confirmed that exact pair | It came from tool output, which may never become memory by itself (`MemoryGuard`) |
| L3 | Confirming happens through a signed-in request from a button, never through a chat sentence | A text that PAI reads must not be able to say "yes" |
| L4 | Lessons are hints for the planner and the repairer. They never run anything and never change risk, approval or a grant | G2 of PAI-ORCH-040 |
| L5 | Everything learned names the chats it came from and is forgotten with them | Same rule as PAI-MEM-012 |
| L6 | The page (phase R3) comes before names (phase R4) | No personal value is stored that the user cannot see and delete |

## 5. Proposed Design

### 5.1 Repair lessons (`memory/repair_lessons.py`)

```python
class RepairLesson(BaseModel):
    capability: str                      # "docker.logs"
    parameter: str                       # "container"
    failure_class: FailureClass          # MISSING_DEPENDENCY
    looked_with: list[str]               # ["docker.ps"], the looks after which the corrected call worked; at most 3
    helped: int = 0                      # repairs that worked
    missed_in_a_row: int = 0             # the hint was given and the step failed the same way
    sources: list[str]                   # session ids, newest last, at most 50
    last_used_at: datetime
```

Key: user + capability + parameter + failure class. Table `repair_lessons` in the main database, so backups contain it. At most 200 per user; the
one unused for longest goes first.

**Written** by `MemoryManager.remember_repair(...)` when all of this is true:

1. `StepRepairer` ended with `REPAIRED`, or a replan replaced a step and the replacement worked.
2. Exactly one parameter changed.
3. At least one look ran before the corrected call.
4. The request was typed or spoken by the user. Not a schedule, skill or agent.

Never from `permission`, a timeout or a lost device: they say nothing about the value.

**Read** in two places:

| Reader | Effect |
|---|---|
| `StepRepairer` | The capability in `looked_with` is offered first |
| Planner prompt | A fixed sentence per lesson, only when the capability is among the shown tools, `helped >= 2`, at most 3 |

The sentence is written by code: "`docker.logs`: `container` was often not found. Run `docker.ps` first and take the value from its result."

**Forgotten** when `missed_in_a_row` reaches 3, after 90 days without use, when its last chat is deleted (`session_forget`), or by the user.

### 5.2 Known names (`memory/known_names.py`)

```python
class KnownName(BaseModel):
    id: str
    phrase: str                          # the user's own words, quoted from their message: "the web container"
    value: str                           # "web-1"
    capability_family: str               # "docker"
    parameter: str                       # "container"
    device_id: str | None                # a name is valid on one device
    confirmed_at: datetime
    stale: bool = False                  # the value was not found the last time
    sources: list[str]
```

1. After a request whose step was repaired, code compares the old value (written by the user) with the new one that worked.
2. If the step ran and the pair is new, the server stores a **proposal** for 24 hours and the answer shows a button:
   "Remember that *the web container* is `web-1` on *server*?" At most one per request, and never again for a pair that was declined.
3. The button sends only the proposal's id. The server stores its own copy of the pair, after `MemoryGuard.inspect_preference`.
4. The planner gets the line `KNOWN NAME: "the web container" = web-1 (docker, on server)` when the phrase is in the goal and the family is shown.
5. When the value is not found any more, the name becomes `stale` and is not used until it is confirmed again. PAI does not replace it by itself.

**Not proposed:** secrets (`MemoryScanner`), values longer than 200 characters, parameters of HIGH-risk or bound capabilities, and
`DESTRUCTIVE_PARAMETERS`. A known name also does not count as "named by the user" for those: they keep asking.

### 5.3 The page "What PAI has learned"

| Route (owner only) | Use |
|---|---|
| `GET /account/learned` | Lessons as fixed sentences, names, and plan pitfalls per kind of request |
| `DELETE /account/learned/{kind}/{id}` | Forget one |
| `DELETE /account/learned` | Forget all, after a second question |
| `POST /account/learned/names/{proposal_id}` | Confirm (5.2) |
| `DELETE /account/learned/proposals/{proposal_id}` | Decline |

In the app (Profile) and on the web Settings page, both looks. Admins see counts only, as for skills.

### 5.4 Settings (`memory.learning`, reload group `memory_learning`)

| Key | Default |
|---|---|
| `repair_lessons` | `false` |
| `known_names` | `false` |
| `hint_after_repairs` | 2 |
| `drop_after_misses` | 3 |
| `max_per_user` | 200 |
| `unused_days` | 90 |

## 6. Security

| Risk | Rule | Test |
|---|---|---|
| Planted text becomes memory | L1, L2 | A tool returns a hostile name: no lesson text, no name without the button |
| A page or file "confirms" a name | L3 | "yes, remember it" in a chat, a file and a tool result changes nothing |
| A poisoned name sends data to the wrong place | Not proposed for sending, deleting or HIGH-risk parameters | One test per group |
| A lesson weakens an approval | L4 | The same step asks with and without the lesson |
| Another user's lessons | Every read and write takes the user id, `ValueError` without | Two users |
| Learned data survives a deleted chat | L5 | Extend the `session_forget` tests |

## 7. Testing and Validation

Phase R1 needs no new feature, only a measurement:

1. Add a switch to the live planner runner that gives scenarios the pitfall a failed first try would have stored.
2. Dev scenarios, 3 runs, with and without; then held-out totals once.
3. **Decision rule for `plan_lessons`:** corrections per request drop, and pass rates of dev and held-out do not. A hint that makes its own class of
   scenario worse is removed from `HINTS`.

For R2 and R4, the execution scenarios of PAI-ORCH-039 section 9 are run **twice in a row**. Wanted: the second run needs no repair. Also: the
name has changed in between (goes stale, is looked up again), and two devices have the same phrase.

## 8. Implementation Plan

| Phase | Work | Depends on | Done when |
|---|---|---|---|
| R1 | Measure `plan_lessons` | | Numbers in [plan_lessons.md](plan_lessons.md) and a decision |
| R2 | Repair lessons, stored and read by the repairer and the planner | PAI-ORCH-039 phase 1 | The second run needs clearly fewer repairs; no drop in the planner tiers |
| R3 | The page and routes, for lessons and pitfalls | R2 | Everything stored can be seen and deleted in app and web |
| R4 | Known names with proposals | R3 | Section 6 tests; the second run needs no repair for a confirmed name |

One pull request per phase. **Rollback:** the switches. Stored rows are then not read, and can still be deleted on the page.

## 9. Open Decisions

| Question | Recommendation |
|---|---|
| May the user type names in by hand? | Yes, on the page, in R4: it is the user's own input |
| Should lessons of all users be combined for the default hints? | No. An admin may read the counts and improve the prompt |

## 10. Design Alternatives

| Alternative | Decision |
|---|---|
| Let a model write the lesson as text | Rejected (L1): free text from failures is the easiest way to plant an instruction |
| Store the name at once and let the user undo it | Rejected (L2): a wrong name would be used before anybody sees it |
| Put it into `Workflow` of procedural memory | Rejected: that is keyed by the words of the goal, a lesson by the tool |

## 11. Known Limitations

- Only one changed parameter is learned. Two at once say nothing certain about either.
- A lesson is per tool, not per device. Section 5.2 is per device, because names are.

## 12. Build design (checked against the code, 2027-01-02)

Where this section and an earlier one differ, this section is the newer one. It changes no fixed decision.

### What the draft does not say

| Topic | What to build |
|---|---|
| New tables | `repair_lessons` (R2), name proposals and known names (R4). Lessons with `sources` join `storage/session_purge.py` or a step of `chat_deletion/steps.py`; every table joins user deletion (`tests/storage/test_user_deletion.py`). Backups take all tables by themselves |
| Script plans | `plan_lessons` codes come from the JSON checker. Script mistakes have their own codes (`ScriptErrorCode`) and teach nothing today. Scripts are the default since #710, so measuring `plan_lessons` as it is covers only the fallback. R1 first counts script corrections by code; script pitfalls are built if they repeat, and then measured |
| Hints in scripts | Written with script names (`server.docker.ps`) by the catalogue's table; the lesson stores capability ids |
| Where the block goes | A field of `PlanningInputs`, beside `situation`, in both prompts |
| A write from a replan | `RecoveryFlow.replan` knows the failed and the replacing call; `remember_repair` is called there and by `StepRepairer`, never from a script written again (it may change more than one value) |

### Work items

| Phase | Pull requests |
|---|---|
| R1 | Runner switch, measurement, decision in `plan_lessons.md`. No product code unless the decision changes a default |
| R2 | (a) model, repository, write rules, forgetting, section 6 tests. (b) the two readers and the prompt versions |
| R3 | (a) routes. (b) web page and app screen, both looks |
| R4 | (a) proposals, confirm and decline routes, guard. (b) buttons, planner line, stale handling |

**Done when** additionally: deleting a chat and deleting a user leave no row (tests).

### R2 as built (2027-01-02)

- `memory/repair_lessons.py` (`RepairLessons`, table `repair_lessons`), settings `memory.learning` (reload group `memory_learning`). Writes go through `MemoryManager.remember_repair` / `observe_repairs`; `orchestration/repair_learning.py` takes them from a replan and from each run, `StepRepairer` writes its own.
- A miss is counted in one place (after a stage ran) and only for a lesson the planner is told (`helped >= hint_after_repairs`); a first-try success of that tool starts the count again.
- The planner block is `WHAT FAILED BEFORE` (`goal_decomposition` v1.3.28, `planning.script` v1.9.0), at most three lines, script names in a script.
- Proven by `tests/memory/test_repair_lessons.py`. **Not measured:** whether the second run of the execution scenarios needs fewer repairs (section 7).

### R3 as built (2027-01-02)

- `GET /account/learned` returns one list (`lesson`, `pitfall`), each with a sentence written by code; `DELETE /account/learned/{kind}/{id}` and `DELETE /account/learned`. Owner only; available also while learning is off, so stored entries can always be removed. Forgetting a pitfall keeps the steps that worked.
- Settings section "What PAI has learned" on the web and in the app, both looks. Admin counts are not built.
- Proven by `tests/server/test_learned_api.py`, `tests/admin/js/web_learned.test.mjs`, `frontend/test/learned/learned_test.dart`.

### R4 as built (2027-01-02)

- `memory/known_names.py`, table `known_names` (proposed, confirmed, declined). Settings `memory.learning.known_names`.
- The question is a card above the chat box (web and app), read from `GET /account/learned/proposals` after each reply, not part of the reply itself. `POST /account/learned/names/{id}` confirms, `DELETE /account/learned/proposals/{id}` declines; confirmed names are on the "learned" page.
- Never proposed for bound, destructive, HIGH-risk or hard-to-undo tools, for a value the memory guard refuses **or changes** (it redacts a secret and still says allowed), or with quotes, backticks, angle brackets or a second line. The phrase must be in the user's own message.
- Planner line `KNOWN NAME` (`goal_decomposition` v1.3.29, `planning.script` v1.10.0). A failed step that used the value makes the name stale.
- Limits: a replan's replacement takes its value by reference, so proposals come from step repair; typing a name by hand on the page is not built; not measured on the execution scenarios.
- Found while testing: `MemoryScanner` does not recognise an `sk-proj-...` key (hyphens); such a value would pass the guard.
- Proven by `tests/memory/test_known_names.py`, `tests/server/test_learned_api.py`, `frontend/test/learned/learned_test.dart`.

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First design |
| 1.1 | 2027-01-02 | Build design added after checking the draft against the code |
| 1.2 | 2027-01-02 | R2 built |
| 1.3 | 2027-01-02 | R3 built |
| 1.4 | 2027-01-02 | R4 built |

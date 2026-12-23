# Built-in to-do list

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-012 |
| Title | Built-in to-do list |
| Module | [12 Built-in Plugins](README.md) |
| Status | Approved |
| Implementation status | Part A built (2026-12-23): table, capabilities, reminders, API. Part B (the screens) is next |
| Created / Updated | 2026-12-23 / 2026-12-23 |
| Version | 0.2 |
| Related | [notes.md](notes.md) (PAI-BIP-003, the pattern this follows), [builtin_layout.md](builtin_layout.md) (PAI-BIP-009), [integrations_mcp.md](../02_plugin_system/integrations_mcp.md) (PAI-PLG-019) |
| Implementation references | `src/pai/todo/`, `src/pai/api/routes/todo.py`. Expected: `frontend/lib/ui/todo/` |

## 2. Problem Statement

PAI can remind the user (Schedules) and keep text (Notes), but it has no list of things the user has to do. The Tasks screen lists
jobs PAI ran. "What is due today?" and "tick off the milk" have no answer. The owner chose a built-in list over connecting Todoist
(2026-12-23): the data stays on the server, and reminders exist already.

## 3. Goals and Non-Goals

### Goals
- Add, list, change, tick off, reopen and delete to-dos from chat, voice, skills, agents and a screen.
- A due day or a due time, and a reminder when the user wants one.
- "What is due today?" and "what is overdue?" answered in the user's own time zone, computed in code.

### Non-Goals (version 1)
- Repeating to-dos (a repeating reminder already exists), sub-tasks, priorities, sharing, attachments, import from other services.

## 4. Current Implementation

Part A is built as section 5 says. `agents/productivity.py` still names `todo.create` and `todo.list` in an old stub that nothing calls.

## 5. Proposed Design

A built-in plugin like Notes: off until the user switches it on, one package `src/pai/todo/` (`plugin.py`, `handlers.py`, `store.py`,
`README.md`).

**Name.** The family is `todo.`, because `task.` already means PAI's own jobs. The app calls it "To-do", next to "Tasks".

**Data.** One table, `todos`: `id`, `user_id`, `title` (200 characters), `note` (2,000), `list_name` (default "To-do"), `due_on` (a date) or
`due_at` (a time; `due_on` is then its local day), `schedule_id` (its reminder), `created_at`, `done_at` (empty = open). A list is only a name on the item, so there is no
second table. At most 2,000 open items per user. Every query filters by `user_id`.

**Capabilities**

| Capability | Does | Asks first |
|---|---|---|
| `todo.add` | Adds one or several `titles`, sharing the list, due date, note and reminder given | no |
| `todo.list` | Open items by list, `due: today, overdue, week, any`, or done ones; result `items`, `count` and the names of the `lists` | no |
| `todo.update` | Changes title, note, list, due date or reminder | no |
| `todo.complete` / `todo.reopen` | Ticks off or reopens | no |
| `todo.delete` | Deletes for good | yes, as `notes.delete` does |

- An item is found by its id or its title through `common/ref_match.resolve_ref`, as notes and schedules are: one match is used, several are
  listed back and nothing changes. When no title is equal, the one title holding all the given words is used ("milk" finds "Buy milk"),
  except for `todo.delete`, which needs the whole title.
- "Shopping" and "shopping list" are the same list, in any capitals. "Today", "overdue" and "week" (today and the next 6 days) are
  computed in the time zone of the user's profile, else the server's.
- `todo.list` may be the first step of a staged plan (`stage_first.PROBE_CAPABILITY_IDS`). The items are not trusted output: text a
  plan copied from the web may be in them, so using one in a later action asks again.
- `todo.list` declares its item shape, so a plan can filter it (`data.select`) or use it in a later step.
- Titles and notes are data in every prompt, never instructions.

**Reminders.** "Remind me" creates a normal one-time schedule, in the same transaction as the item, and keeps its id. A day without a time reminds
at 09:00; a time that has passed is refused. Ticking off or deleting the item
deletes the reminder; changing the due time or title moves it; reopening does not bring it back. There is no second timer.

**API and screens.** `GET|POST /todos`, `PATCH|DELETE /todos/{id}`; owner only, someone else's item is "not found", 403 while the plugin is
off. The app gets a To-do screen in both looks: Today, Overdue, Later and Done, a quick-add line, tick to complete with an undo. The web
page gets the same list.

## 6. Alternatives considered

| Alternative | Why not |
|---|---|
| Todoist over MCP | The owner prefers to keep the data here; it would be a second reminder system |
| Checklists inside Notes | No due date to query, and ticking one item means rewriting the text |
| Reuse the `tasks` table | It holds jobs with a run state; mixing both would confuse the planner and the Tasks screen |

## 7. Implementation Plan

After phase 1 of the integrations plan (GitHub, Hugging Face). Two pull requests:

| Part | Contents | Done when |
|---|---|---|
| A | Table, store, capabilities, reminders, API | "Add milk to my shopping list", "what is due today?" and "tick off the milk" work from chat |
| B | App screen (both looks), web list | The same from the screen, and a change made in chat shows there |

## 8. Testing

- Today and overdue around midnight and in a time zone other than the server's; an item with a day but no time.
- Another user's item is never listed, changed or deleted. Two items with the same word: the user is asked.
- Ticking off, deleting and moving the due time act on the reminder exactly once.
- The built-in contract tests (`tests/orchestration/test_builtin_*.py`) and `looks_test.dart` in both looks.

## 9. Open questions

None that block part A.

## 10. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-23 | First design |
| 0.2 | 2026-12-23 | Part A built. Adding takes several titles at once; an item is also found by words of its title. `ref_match.norm` keeps letters of every script (ISS-0412) |

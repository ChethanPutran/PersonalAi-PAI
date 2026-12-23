# To-do: the built-in `todo` plugin

A service family (PAI-BIP-009) behind a user switch (off until the user enables it). Design:
[PAI-BIP-012](../../../design_docs/12_builtin_plugins/todo.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`todo_plugin_info`, the switch) and the family declaration (`PLUGIN`) |
| `handlers.py` | the `todo.*` capabilities and their schemas |
| `store.py` | `TodoStore`: the user's items and their reminders, written in one transaction |
| `due.py` | reading a due date; "today", "overdue" and "week" in the user's time zone (no storage) |
| `models.py` | `TodoItem`, `TodoDraft`, `TodoChange`, limits, errors |

- **API.** `GET/POST /todos`, `PATCH/DELETE /todos/{id}` (`api/routes/todo.py`), owner only; someone else's item is 404; 403
  `todo_plugin_disabled` while the switch is off.
- **Reminders** are ordinary one-time schedules (they show in Reminders). Ticking off or deleting an item deletes its reminder, a
  new due date moves it. A day without a time reminds at 09:00.
- **Finding an item.** By id, by its title, or by words only one title has ("milk" finds "Buy milk"). Several matches change
  nothing. Deleting needs the whole title, and asks first (`todo.delete` is MEDIUM risk; the rest is LOW).
- A list is only a name on the item: "Shopping" and "shopping list" are the same one.

Tests: `.venv/bin/python -m pytest tests/todo tests/server/test_todo_api.py -q`.

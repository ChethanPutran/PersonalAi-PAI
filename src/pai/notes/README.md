# Notes: the built-in `notes` plugin

A service family (PAI-BIP-009) behind a user switch (off until the user enables it). Design:
[PAI-BIP-003](../../../design_docs/12_builtin_plugins/notes.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`notes_plugin_info`, the switch) and the family declaration (`PLUGIN`) |
| `handlers.py` | the `notes.*` capabilities, their schemas and `OUTPUTS` (checked against the real handlers in the tests) |
| `store.py` | per-user storage, database or JSON files (`notes.storage`), with quota and size limits |

- **App and API.** The Notes screen uses `GET/POST /notes`, `GET/PUT/DELETE /notes/{id}` (`api/routes/notes.py`, owner
  only; someone else's note is 404; 403 `notes_plugin_disabled` while the switch is off), the same store as `notes.*`.
- **Safety.** Notes are the user's data: `notes.delete` and `notes.organize` are MEDIUM risk in `security/risk/registry.py`.
  A note body a plan saves must be a `$ref`, quoted from the goal, or asked for (`goal_decomposer.CONTENT_PARAMETERS`).

Tests: `.venv/bin/python -m pytest tests/notes tests/server/test_notes_api.py -q`.

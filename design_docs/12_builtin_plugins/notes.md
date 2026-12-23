# Notes built-in plugin

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-003 |
| Title | Notes: per-user notes by chat capability and by the app's REST API |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/notes` (18) and `tests/server/test_notes_api.py` (3) passed 2026-12-11; Flutter `test/notes` not run |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [builtin_switching_and_text](builtin_switching_and_text.md), [configuration_system](../00_project_foundation/configuration_system.md) |
| Implementation references | `src/pai/notes/store.py`, `src/pai/notes/plugin.py` (catalog entry, `PLUGIN`), `src/pai/notes/handlers.py` (capabilities), `src/pai/api/routes/notes.py`, `src/pai/config/models/web_search.py` (`NotesConfig`), `src/pai/storage/models.py` (`NoteModel`) |

## 2. Problem

Let the user (and PAI on their behalf) keep short notes that are strictly theirs, searchable, taggable and linkable, without a device.

## 3. Current implementation

**Storage** (`store.py`, chosen by `notes.storage`, restart to change, notes are not copied across):
- `DatabaseNoteStore`: table `notes` (`NoteModel`), id = 16 hex chars, `tags` and `links` JSON columns.
- `FileNoteStore`: `<files_dir>/<sanitized user>/<id>.json`; the id must match `[0-9a-f]{16}` before any path is built.
Both enforce `max_notes_per_user` (default 5000) in `create`; **the size limit `max_chars_per_note` (20 000) is enforced by the
callers**, not the stores (capability `_text`, REST `_check`). Tags: lower-cased, 40 chars, at most 20. Someone else's note reads as
"Note not found" (`_own`, `store.py:65-70`).

**Capabilities** (ten, `plugin.py:15-16`): `create, list, get, update, delete, search, tag, link, organize, export`. `delete` and
`organize` (tag rename/merge/delete across all notes) **ask first**. `link` is two-way, at most 50 links per note, both notes must be
the caller's; deleting a note removes the dangling links on the other side. `search` scores title x3, tags x2, body count (max 5) per
token (8 tokens), newest first on ties. `export` returns Markdown or JSON text, capped at 200 000 chars, up to 200 ids.

**REST** (`api/routes/notes.py`): `GET/POST /notes`, `GET/PUT/DELETE /notes/{id}`; every route depends on `require_notes_enabled`
(403 `notes_plugin_disabled` while the user's switch is off), owner only (404 otherwise), list limit up to 200, quota error = 409.
The app's own delete does not go through the confirmation dialog (the user is the actor).

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/notes tests/server/test_notes_api.py -q -p no:cacheprovider` is inside the module run
(111 passed, 4 skipped overall). Capability output shapes are validated against the real handlers in `tests/notes/test_notes.py`.

## 5. Known limitations

- `list` and `search` load every note of the user into memory and filter in Python (`store.py` `list`; `plugin.py` `_everything` asks for
  100 000): fine at the 5000-note quota, wasteful for the database store (no SQL filter, no index).
- No concurrency control on update (last write wins; the file store rewrites whole files).
- `tag`/`organize` read then write per note, so they are not atomic across notes.
- No encryption at rest; `SECURITY__ENCRYPTION_KEY` is reserved and unused (CLAUDE.md).
- Per-note size is not enforced by the store itself: a new caller of the store must check it.

## 6. Tests

`tests/notes/test_notes.py` (18, both stores), `tests/server/test_notes_api.py` (3: list/get/filter/isolation, create/edit/rename/delete/isolation, routes refuse while the plugin is off). Names in the first file include path tricks in the file store, quota, search ranking, two-way links, tag organize, export scope, ask-first, output shapes.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-12 | 1.1 | `notes.get/update/delete/tag/link` accept the note's exact title as well as its id (`pai/common/ref_match.py`; one match only, several = error listing them) | The planner cannot know generated ids (ISS-0224) |
| 2026-12-23 | - | A note with a title in a non-Latin script is found by its title too | ISS-0412 |

## Change 2026-12-22 (low-severity batch)

ISS-0075: both note stores enforce the per-note size (`check_size`). Test: `tests/notes/test_notes.py`.

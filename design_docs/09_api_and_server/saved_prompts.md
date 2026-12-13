# Saved Prompts

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-007 |
| Title | Saved prompts: requests the user keeps to run again |
| Module | [09 API and server](README.md) |
| Status | Approved |
| Implementation status | Backend implemented and tested; the app screen follows (PAI-FE-008 T13b) |
| Owner | API / server |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 1.0 |
| Related Documents | [Home and Command Center](../13_frontend/home_command_center.md), [User accounts and settings](user_accounts_and_settings.md), [Storage and migrations](storage_and_migrations.md) |
| Related ADRs | none |
| Implementation References | `src/pai/api/routes/saved_prompts.py`, `src/pai/models/saved_prompt.py`, `src/pai/storage/repositories/saved_prompt.py`, `storage/models.py` (`SavedPromptModel`), `tests/server/test_saved_prompts_api.py` |

## 2. Problem Statement

People repeat requests ("summarize my inbox", "check disk space on the server"). Home offers curated starters, but
nothing lets a user keep their own. A saved request must never become a way around approvals.

## 3. Goals and Non-Goals

Goals: save a request with an optional title, list, delete, and note that it was used again (so recent ones come first).

Non-goals: running a saved prompt on the server, saving parameters or approvals, parameterised workflows (T13c, own
design), scheduling from a saved prompt (the existing Automations screen already schedules a goal).

## 4. Current Implementation

Table `saved_prompts` (`id`, `user_id` indexed, `title` 120, `text`, `created_at`, `last_used_at`), created by
`create_all`. Routes under `/saved-prompts` (login required, owner only, someone else's prompt is 404 for every verb):

| Route | What it does |
|---|---|
| `GET /saved-prompts` | The caller's prompts, most recently used (else newest) first |
| `POST /saved-prompts` | `{text, title?}`; text 1 to 4000 characters, blank refused (422); a blank title is the first line of the text; at most 100 per user (409 `saved_prompt_limit`) |
| `POST /saved-prompts/{id}/used` | Sets `last_used_at`; runs nothing |
| `DELETE /saved-prompts/{id}` | 204, or 404 |

Pydantic models in `pai/models/saved_prompt.py` carry the limits as named constants.

## 5. Security

The server stores only the user's own words and executes nothing. "Run again" is the app putting the text into the
normal chat input, so planning, authorization, risk checks and confirmations happen at run time exactly as for a typed
request; nothing approved earlier is stored with a prompt. Reads and writes name the owner in every query.

## 6. Known Limitations

Prompts are plain text with no placeholders (see T13c). No sharing between users, no search, no edit (delete and save
again).

## 7. Implementation Status and Verification

Verified by `tests/server/test_saved_prompts_api.py` (ownership for every verb, validation, ordering, per-user cap).

## 8. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-13 | 1.0 | Created with the backend routes (PAI-FE-008 T13b) |

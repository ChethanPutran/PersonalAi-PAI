

## 32. Implementation notes: `/entries/*` for a parameter that takes a list of files

Decision (owner, 2026-12-11): accept `/entries/*` of a `files.list` for a parameter that takes a LIST of files. Today that is `files.read_many` `paths` only (`artifacts.ARRAY_FILE_PARAMETERS`).
- **Plan time**: `file_reference_problem` accepts exactly `/entries/*` from `files.list` for such a parameter; every other reference (`/entries`, `/details`, `/entries/*/x`, or `/entries/*` for a one-file or text parameter) is refused as before, with the targeted message (section 31).
- **Run time** (`dag_scheduler._resolve_task_references`): `listing_entry_handles` turns EVERY entry into a handle with the same per-entry rules as `/entries/N` (a relative name never leaves the listed folder; absolute names are kept; the device re-checks its folder rules on each path). All or nothing: an empty listing, more than `MAX_LISTED_FILES` (64), or one unusable entry is `reference_unresolved`; there is never a partial list.
- **Device**: the resolved list is on the device that listed it and is never copied: a task pinned to another device is `reference_needs_transfer`, and `FileStager.stage` refuses a list whose device differs from the target (`FILE_LIST_REFS_KEY`, `file_list_refs`). Trace input records show `kind: file_list` and a count, never the paths.
- **Taint and consent**: unchanged. The listing output is untrusted like any file result, so the consumer is marked tainted and asks once; `files.read_many` also asks (manifest `requireConfirmation`).
- **Prompt and plugin**: `planning.goal_decomposition` v1.3.2 teaches the form; `files_server` 1.1.5 says `paths` may be all entries of a `files.list`.
- Tests: `tests/planning/test_task_references_files.py` (plan-time acceptance and refusals, a run through the scheduler, empty/unusable listings, a task pinned elsewhere, the stager), `tests/prompts/test_goal_decomposition_task_references.py`.
- Still not done: `*` for other list parameters (none exist yet), copying a listed set between devices.

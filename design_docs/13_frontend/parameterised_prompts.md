# Parameterised Prompts

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-009 |
| Title | Saved prompts with fill-in blanks |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Implementation status | Implemented (app only) |
| Owner | Frontend |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 1.0 |
| Related Documents | [Home and Command Center](home_command_center.md) (T13c), Saved Prompts (PAI-API-007, PR #340) |
| Related ADRs | none |
| Implementation References | `frontend/lib/home/prompt_template.dart`, `frontend/lib/ui/home/prompt_parameters_dialog.dart`, `frontend/lib/ui/home/saved_prompts_section.dart`, `frontend/test/home/prompt_template_test.dart`, `frontend/test/ui/prompt_parameters_test.dart` |

## 2. Problem Statement

A saved prompt is fixed text. People repeat the same request with one part changed ("check disk space on {server}",
"summarize {document}"). Without blanks they must edit the text each time or save many near copies.

## 3. Goals and Non-Goals

Goals: a saved prompt may contain named blanks written `{name}`; using it asks for each blank, then puts the finished
request into the Home input like any other.

Non-goals: a workflow engine, step graphs, conditionals, defaults, typed values, server-side substitution, running
anything without the user sending the request. The word "workflow" in the original notes is met by "a request you reuse
with different values"; multi-step work stays the planner's job.

## 4. Design

Pure client-side. Nothing changes on the server: the saved text keeps its `{blanks}` (up to the existing 4000
characters) and the server never interprets them.

| Rule | Detail |
|---|---|
| Blank syntax | `{name}`: a letter, then letters, digits, spaces or underscores, at most 30 characters |
| Literal braces | `{{` and `}}` are a literal `{` and `}`; any other brace (for example JSON in a request) is left as written |
| Same name twice | asked once, filled everywhere |
| Order | the order of first appearance |
| Values | trimmed; each must be non-empty and at most 500 characters; the dialog's Use button stays disabled until all are valid |
| Result | the filled text goes into the Home input, never sent; the user reads it and sends it |

## 5. Security

The filled text is the user's own typing placed in their own request, then sent through the normal chat pipeline:
planning, authorization, risk checks and confirmations run at send time as for any request. A value can contain a
`{brace}`: substitution is one pass, so a value is never re-expanded. Nothing is stored beyond the existing prompt.

## 6. Error Handling

A prompt with no blanks behaves exactly as before. A cancelled dialog changes nothing (the input and the list are
untouched, the use is not recorded).

## 7. Testing

Unit tests for parsing and filling (duplicates, escapes, stray braces, empty and over-long values, no re-expansion);
widget tests for the dialog and for the list opening it.

## 8. Known Limitations

No saved defaults, no choice lists, no per-blank hints. A prompt with a literal `{word}` that is meant as text must write
`{{word}}`. Existing saved prompts that already contain such text will ask for it once; cancelling leaves them usable
by editing.

## 9. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-13 | 1.0 | Created and implemented (PAI-FE-008 T13c) |

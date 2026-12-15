# Built-in plugin switching and the `text` family

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-008 |
| Title | How a built-in family is switched per user, `text.summarize` and `text.render_list` |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified: `tests/orchestration/test_builtin_plugin_gating.py` (6) and `tests/server/test_builtin_plugins_api.py` (7) passed 2026-12-11 |
| Created / Updated | 2026-12-11 / 2026-12-14 |
| Version | 1.0 |
| Related | [capability routing](../01_orchestration/capability_routing.md) (declaration and routing: not repeated), [documents_and_formats](documents_and_formats.md) |
| Implementation references | `src/pai/orchestration/builtin_plugins.py` (`register_user_switches`), `capability_router.py:466-472,697-705`, `src/pai/plugins/manager.py:177-199`, `src/pai/text/plugin.py`, `src/pai/text/handlers.py`, `src/pai/dataops/render.py`, `src/pai/dataops/handlers.py`, `src/pai/dataops/plugin.py` (moved by [PAI-BIP-009](builtin_layout.md); was `src/pai/textlist/`), `src/pai/orchestration/builtin_plugin_list.py` |

## 2. Problem

A backend-provided family must not appear for a user who never agreed to it, but also needs no per-device install.

## 3. Current implementation

**Switch**: a family with `info=<plugin_info factory>` is registered with the plugin manager (`register_user_switches`, whether or not its service exists:
the switch is the user's). The user turns it on with `POST /plugins/{id}/enable` (listed at `GET /account/plugins`). The router builds each user's index and skips a
built-in capability whose `requires_user_enable` is set unless one of its `plugin_id`s is in that user's enabled set; with no row the answer is "off"
(`capability_router.py:466-472`; `_user_enabled_plugin_ids` reads `UserPluginRepository`; with no session factory the set is empty). So the default is OFF, confirmed.
Per-device remote switches do not apply to these families. The four families in this module that carry a switch: `web_search`, `maps`, `notes`, and `documents`
(note: the `BuiltinPlugin` id of documents is `document`, matching the `document.` capability prefix, while its `PluginInfo` id is `documents`; the stamp uses the info id).
`agent` (module 11) also does. `text` has no `info=`, so it is not user-switched.

**`text.summarize`** (`text/handlers.py`, declared in `text/plugin.py`): offered only when a model router exists. Parameters `text` (normally a `$ref` to an earlier task's output) and `instruction`
(500 chars). The text is cut to 30 000 chars and sent through `ask_about_untrusted` (fenced, boundary markers escaped, system prompt says the text is DATA and never to be obeyed,
answer through the response guard, empty answer an error). The output is untrusted by the taint rules (not on the trusted allow-list), so a later write asks again
([task references](../01_orchestration/README.md)). `summarize_text` is shared by `document.summarize` and the structure summaries.

**Safety consistency**: `web.get_page_metadata` and `web.resolve_url` are MEDIUM risk and ask first; ask-first declarations live in the capability definitions, risk levels in `security/risk/registry.py`
(kept consistent by `tests/security/test_builtin_safety_consistency.py`, not run here).

### `text.render_list` (ISS-0298, 2026-12-14)

A LIST result (`maps.search_places` `/results`, `web.search` `/results`) cannot fill a text parameter and nothing converts it by
itself, so "save the top three coffee shops in a note" had no valid plan. `text.render_list` is the explicit conversion, in
code, with no model call (family `text_render`, package `pai/dataops` since PAI-BIP-009 (was `pai/textlist`), no dependencies, always offered, LOW risk, no
confirmation; the capability selector files it under the `text` family).

- Parameters: `items` (the list, normally `{"$ref": {"task": "t1", "path": "/results"}}`), `field` or `fields` (what to take from
  each object item), `template` such as `"- {name} ({address})"`, `separator`, `max_items` (default 50, hard cap 200),
  `max_chars` (default 8000, hard cap 20000).
- Result `{text, count, dropped, truncated, missing_fields}` (declared `output=`, validated in `tests/dataops/test_render_list.py`). The planner
  references `/text` of this step in the note body or file content; `output_reference_problem` and the scheduler already accept an
  array into `items` and a string `/text` into a text parameter, while a list straight into a text parameter is still refused.
- Safe formatting: a template may only name top-level item fields as `{name}`; anything else (`{name.x}`, `{name!r}`,
  `{name:>9}`, `{0}`, `{}`, `%(name)s`) stays literal text, so there is no attribute access or format-spec trick. An unknown field
  renders empty and is listed in `missing_fields`. Each value becomes ONE line (control characters and line breaks turned into
  spaces, 500 characters at most), so an item cannot forge extra list lines or markdown headings.
- Truncation is never silent: items beyond `max_items` or `max_chars` are counted in `dropped` (whole items are dropped; a single
  line longer than the limit is cut) and `truncated` is true.
- The text is built from untrusted items, so the result is NOT on the taint allow-list (`taint.output_untrusted("text.render_list")`
  is true): a note created from it asks the user again, once only, exactly as for a note made from the web text directly
  (`tests/dataops/test_render_list.py`, `tests/orchestration/test_builtin_plugins.py`).
- Prompt `goal_decomposition` v1.3.12 tells the planner: a list never fills a text parameter; add `text.render_list` and reference its
  `/text`; if the user only wants to see the list, add no step.

## 4. Status with evidence

Verified: gating tests passed in the module run (`111 passed, 4 skipped`), including `test_hidden_until_enabled_then_offered` and `test_plugin_info_matches_capabilities`.

## 5. Known limitations

- Two ids for documents (`document` vs `documents`) is easy to get wrong when adding a family; `tests/orchestration/test_builtin_plugin_gating.py` covers the parametrised ids.
- The switch is read from the database on every index build; there is no caching layer in this path (router invalidation covers rebuild).
- `text.render_list` is covered by `tests/dataops/test_render_list.py` (renderer, hostile templates, schema validation of the real result, planner acceptance, taint).
- No test calls `summarize_text` itself that I could find: `grep -rl 'text.summarize\|summarize_text' tests` lists registration, planning and pending-question tests (and `documents/test_spreadsheet_tools.py`, skipped here); `tests/text` does not exist.

## 6. Tests

`tests/orchestration/test_builtin_plugin_gating.py`, `tests/server/test_builtin_plugins_api.py`, `tests/dataops/test_render_list.py`; routing tests are listed in [capability routing](../01_orchestration/capability_routing.md).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-14 | 1.1 | Added `text.render_list` | A list result could not be saved as text (ISS-0298) |

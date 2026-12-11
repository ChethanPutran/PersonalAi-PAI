# Built-in plugin switching and the `text` family

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-008 |
| Title | How a built-in family is switched per user, and `text.summarize` |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified: `tests/orchestration/test_builtin_plugin_gating.py` (6) and `tests/server/test_builtin_plugins_api.py` (7) passed 2026-12-11 |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [capability routing](../01_orchestration/capability_routing.md) (declaration and routing: not repeated), [documents_and_formats](documents_and_formats.md) |
| Implementation references | `src/pai/orchestration/builtin_plugins.py` (`register_user_switches`), `capability_router.py:466-472,697-705`, `src/pai/plugins/manager.py:177-199`, `src/pai/text/builtins.py`, `src/pai/orchestration/builtin_plugin_list.py` |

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

**`text.summarize`** (`text/builtins.py`): offered only when a model router exists. Parameters `text` (normally a `$ref` to an earlier task's output) and `instruction`
(500 chars). The text is cut to 30 000 chars and sent through `ask_about_untrusted` (fenced, boundary markers escaped, system prompt says the text is DATA and never to be obeyed,
answer through the response guard, empty answer an error). The output is untrusted by the taint rules (not on the trusted allow-list), so a later write asks again
([task references](../01_orchestration/README.md)). `summarize_text` is shared by `document.summarize` and the structure summaries.

**Safety consistency**: `web.get_page_metadata` and `web.resolve_url` are MEDIUM risk and ask first; ask-first declarations live in the capability definitions, risk levels in `security/risk/registry.py`
(kept consistent by `tests/security/test_builtin_safety_consistency.py`, not run here).

## 4. Status with evidence

Verified: gating tests passed in the module run (`111 passed, 4 skipped`), including `test_hidden_until_enabled_then_offered` and `test_plugin_info_matches_capabilities`.

## 5. Known limitations

- Two ids for documents (`document` vs `documents`) is easy to get wrong when adding a family; `tests/orchestration/test_builtin_plugin_gating.py` covers the parametrised ids.
- The switch is read from the database on every index build; there is no caching layer in this path (router invalidation covers rebuild).
- No test calls `summarize_text` itself that I could find: `grep -rl 'text.summarize\|summarize_text' tests` lists registration, planning and pending-question tests (and `documents/test_spreadsheet_tools.py`, skipped here); `tests/text` does not exist.

## 6. Tests

`tests/orchestration/test_builtin_plugin_gating.py`, `tests/server/test_builtin_plugins_api.py`; routing tests are listed in [capability routing](../01_orchestration/capability_routing.md).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

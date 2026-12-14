# Plan-Level Scenario Tests (live model, tier A)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-030 |
| Title | 32 goals planned against a fake server + laptop + phone fleet with a real model |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented; 32 scenarios, no known planner defects (xfail) left after prompt v1.3.12; run on Qwen3-32B-AWQ 2026-12-14 |
| Created / Updated | 2026-12-14 / 2026-12-14 |
| Version | 1.0 |
| Related | [replan_on_failure.md](replan_on_failure.md), [staged_planning.md](staged_planning.md), [../../02_plugin_system/file_path_resolution.md](../../02_plugin_system/file_path_resolution.md) |
| Implementation references | `tests/planning/live/fleet.py`, `scenarios.py`, `test_scenarios_live.py`, `harness.py` (`build_planner(retrieval=)`), `builtin_catalog.json` (78 built-ins) |

## 2. Problem Statement

The live tests covered single features. Nothing checked whole goals across devices, the built-in families and the real manifests.

## 3. Design

- A fleet of three fake devices (server `catanzaro`, laptop, phone), each with the plugins it really has (real manifests), and the built-in families switched on. Planner stack is the production one with `capability_retrieval` in `hybrid`.
- `scenarios.py` holds the goals as data: expected capabilities (`uses`), forbidden ones, device (`on_device`, an unpinned step is accepted when only that device offers the capability), order (`after`), data flow (`reads`, followed through intermediate steps), `asks`, forbidden text.
- Meta tests: ids unique, every named capability exists, every fleet plugin and built-in family is exercised by some scenario.
- Real defects are NOT loosened away: they are `KNOWN_PLANNER_GAPS` (xfail, not strict). A fix shows as XPASS; remove the entry then.
- Tier B (in-process end to end, fake devices) and tier C (running stack) are not built yet.

## 4. Known Limitations

Planner defects found by the first run (ISS-0298) and what was done, 3 samples per scenario on prompt v1.3.10 (before) and v1.3.11 plus code fixes (after; samples lost to a model-server error are not counted):

| Scenario | Cause | Fix | Before | After |
|---|---|---|---|---|
| `arithmetic_and_dates` | prompt + description: shell `bc` instead of `calc.eval` | prompt "pick the capability made for the job"; `calc.eval` description | 0/3 | 3/3 |
| `how_much_have_i_used` | description: `usage.get` did not say budget/spend | prompt + `usage.get` description | 0/3 | 3/3 |
| `watch_and_schedule` | scenario expectation wrong: `watch.create` takes the device as a PARAMETER | check reads `parameters.device` | 0/3 | 2/3 to 3/3 |
| `send_latest_download` | design limit: `transfer.send` cannot take a listing entry; scenario ran without staged planning | scenario planned with `staged_planning` on (`Scenario.staged`); prompt example ending with `plan.continue` | 0/3 | 3/3 |
| `cross_device_pipeline` | scenario expectation too narrow (`files.grep` is the taught way); notification pinned to the server | accept `files.grep`; prompt: a notification for the user takes no `device` | 1/3 | 2/3 |
| `where_am_i_to_hospital` | prompt (asked where the user is); code (`destination` of `maps.*` treated as a file path); `{lat,lng}` rebuilt from fields | prompt; `artifacts.is_path_like_param`; pass the whole `location.get` result | 0/3 | 3/3 clean samples |
| `search_papers` | `/results` list into a text parameter | prompt (a list cannot fill text; reference one item or let the reply list) | 1/3 | 2/3 |
| `coffee_shops_note` | prompt (asked permission); list result into the note body | prompt v1.3.11; v1.3.12 + `text.render_list` for the list | 0/3 | v1.3.11 3/4, v1.3.12 5/5 |
| `research_then_act` | code: an authored checklist counted as made-up content; model uses `document.read` / mid-plan `chat.reply` | `_AUTHORED_DOCUMENT_WORDING` in `_ungrounded_content`; prompt; v1.3.12 + `text.render_list` | 0/3 | v1.3.11 0/4, v1.3.12 4/5 |

Resolved 2026-12-14: the builtin `text.render_list` (PAI-BIP-008) converts a list result to text and prompt v1.3.12 names it; both xfails were removed after 5 live samples each (`KNOWN_PLANNER_GAPS` is empty). `Qwen3-32B-AWQ` also invents capability ids on long plans: see [invented_capability_ids.md](invented_capability_ids.md) (ISS-0313).

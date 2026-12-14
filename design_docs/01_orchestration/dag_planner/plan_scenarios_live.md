# Plan-Level Scenario Tests (live model, tier A)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-030 |
| Title | 32 goals planned against a fake server + laptop + phone fleet with a real model |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented; 32 scenarios, 7 recorded as known planner defects (xfail); run on Qwen3-32B-AWQ 2026-12-14 |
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

Planner defects seen: asks instead of planning the watch (`watch_and_schedule`); `/results` array `$ref`ed into a string parameter (`research_then_act`, `search_papers`); no `location.get` use; asks about location before `maps.search_places`; arithmetic and dates answered inline instead of `calc.eval` / `time.now`; `usage.get` missed; a `$ref` into `transfer.send`, which forbids it (flaky). See ISS-0298.

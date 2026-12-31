# Built-in Plugin Layout and One Contract Format

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-009 |
| Title | One package layout for every built-in family, three groups, and a manifest-shaped description so built-ins pass the same contract checks as device plugins |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (owner, 2026-12-15), built 2026-12-15 |
| Implementation status | Implemented (all four steps of section 7, branch `refactor/builtin-plugin-layout`); contract gaps of the existing built-ins recorded in a shrink-only list (section 8) |
| Created / Updated | 2026-12-15 / 2026-12-15 |
| Version | 1.6 |
| Related | [builtin_switching_and_text](builtin_switching_and_text.md) (PAI-BIP-008), [provider_contract](provider_contract.md) (PAI-BIP-007), [data_dependent_plans.md](../01_orchestration/dag_planner/data_dependent_plans.md) (PAI-ORCH-034 section 4.7, plugin contracts), [capability routing](../01_orchestration/capability_routing.md) |
| Implementation references | `src/pai/orchestration/builtin_plugins.py` (`BuiltinPlugin`, `builtin_manifest`, `builtin_manifest_data`, `BuiltinManifestError`), `src/pai/orchestration/builtin_plugin_list.py`, `src/pai/<family>/plugin.py` + `handlers.py` + `README.md` for every service family, `src/pai/dataops/` (`plugin.py`, `handlers.py`, `render.py`), the deprecated re-exports `src/pai/<family>/builtins.py` and `src/pai/textlist/`, `tests/orchestration/test_builtin_layout.py`, `tests/orchestration/test_builtin_contract.py` + `builtin_contract_known_gaps.json`, `tests/orchestration/test_builtin_quality.py`, `tests/orchestration/test_builtin_plugins.py` |

## 2. Problem Statement

Backend capabilities are declared as `BuiltinPlugin` families (`ALL_BUILTIN_PLUGINS`, 17 entries). The mechanism is uniform; the layout around it is not:

| Inconsistency | Today |
|---|---|
| Where the declaration lives | `maps/plugin.py`, `notes/plugin.py`, `websearch/plugin.py`; `<family>/builtins.py` everywhere else; `agent` has both (`plugin.py` is its user switch info, `builtins.py` its capabilities) |
| Where core families live | `schedule`, `tasks`, `devices`, `assist` in `orchestration/builtins/`; every other family is a top-level package |
| One kind of tool split over three packages | `text.summarize` in `pai/text/`, `text.render_list` in `pai/textlist/`, `text.format` and `data.select` in `pai/dataops/` |
| An odd location | the admin test capabilities (`ADMIN_TEST`) in `pai/api/admin/test_capabilities.py` |
| Two contract standards | device plugins are checked by the registry tests (manifest schema, shared contracts, and from PAI-ORCH-034 phase 5 a description floor and the `unsupported` list); built-ins by `test_builtin_quality.py` (description, object schema, `output=`, confirmation reason). The admin and planner read them through different paths |

A new family has no single pattern to copy, and a contract rule added for device plugins does not reach built-ins.

## 3. Goals and Non-Goals

### Goals

- G1. Every built-in family has the same package layout and the same entry point name.
- G2. Families are grouped by what they are (section 4.1); the small pure-code text and data tools live in one package.
- G3. Every built-in can be described in the device-plugin manifest format, and the same contract tests run over both.
- G4. Pure move and rename: no capability id, parameter, output, risk level, switch, route or behaviour changes. `tests/orchestration/test_builtin_plugins.py` (the snapshot of what families register) passes unchanged.

### Non-Goals

- Turning built-ins into device plugins in `plugin_registry`. Plugins there are artifacts that run on a device and the backend never imports them; built-ins are backend subsystems that need the database, the LLM router, cost and usage limits, the security manager, providers and configuration that reloads at run time (`notes` and `documents` have tables, routes and app screens; `maps` and `web_search` have providers and keys; `watch` and `transfer` coordinate devices; `agent` runs long loops). Moving them would need a server device and an API for each of those, for no gain.
- Changing which families need a user switch, or the switch mechanism (PAI-BIP-008).
- Moving safety facts (risk levels, bound parameters, families refused as `$ref` targets) into the families: they stay in the security and planning packages on purpose (CLAUDE.md, "Built-in plugin declarations").

## 4. Design

### 4.1 Three groups

| Group | Families | Location |
|---|---|---|
| Core system capabilities: part of the orchestrator, always on | `chat.*` (assist), `task.*`, `schedule.*`, `device.*`, `plan.continue` | `pai/orchestration/builtins/` (unchanged) |
| Pure-code tools: no state, no model, no I/O | `data.select`, `text.format`, `text.render_list` | one package, `pai/dataops/` (`textlist` moves in) |
| Service families: state, providers, a model, or devices | `maps`, `notes`, `documents`, `web_search`, `watch`, `transfer` (+ `artifact`), `vision`, `agent`, `text` (`text.summarize` calls a model) | their own top-level packages, one layout (4.2) |

The admin test capabilities move to `pai/admin/test_capabilities.py` beside the other admin code that is not a route (or stay where they are if that package does not exist; decided at build time, recorded in section 7). Decided: they STAY in `pai/api/admin/test_capabilities.py`, because there is no `pai/admin` package (only `pai/admin_ai`, the read-only assistant) and creating one for a single module would be a premature package; `test_builtin_layout.py` names this exception.

### 4.2 One package layout for a service family

```
pai/<family>/
  plugin.py      # PLUGIN = BuiltinPlugin(...): the ONLY place the family is declared
  handlers.py    # the capability handlers (what `build(deps)` wires)
  service.py     # state, providers, storage (only if the family has any)
  README.md      # what it does, its safety rules, its tests
```

- `plugin.py` is the one entry point name. Families that use `builtins.py` today rename it to `plugin.py` (handlers move to `handlers.py` when the file holds both). `agent/plugin.py` (switch info) and `agent/builtins.py` (capabilities) merge into one `plugin.py`.
- Other modules a family needs (providers, formats, geo, ...) stay as they are; the layout fixes only the entry point, the handlers and the README.
- `builtin_plugin_list.py` imports `PLUGIN` from `pai.<family>.plugin` for every service family.
- Old import paths keep working for one release through a re-export in the old module (a one-line import with a deprecation comment), so external scripts and the admin Plugin Lab do not break; the re-exports are removed in the next cleanup (done 2026-12-31).

### 4.3 One contract format

A function `builtin_manifest(plugin: BuiltinPlugin, capabilities) -> PluginManifest` (in `pai/orchestration/builtin_plugins.py`; as built it takes the family's registered capabilities, the output of `BuiltinPluginSet.build`, because building them needs the application's services) builds the device-plugin manifest model (`pai/plugins/manifest_models.py`) from a family's registered capabilities: id, version (the backend version), capabilities with `parameters` (their JSON schema), `outputSchema` (from `output=`), risk (read from the security registry, never declared by the family), keywords and `builtin: true`. It is a view, generated at run time; nothing is written to `plugin_registry`.

As built: the manifest model is strict and has no `builtin` or `keywords` field, so both go in `metadata` (`builtin`, `family`, `userSwitch`, `keywords`); the runtime is `kind: server` with `deviceTypes: [server]` (the format requires the pair), `nativeModule` is the family's package, `version` and `minPaiVersion` are `RUNTIME_VERSION`, `schemaVersion` is the newest the backend reads, license MIT (the repository's). Risk is `classify_risk(id)`, the lookup the planner already uses (`foreach`, `stage_first`): an explicit entry, otherwise the registry's own default (MEDIUM), never LOW. A capability without an explicit entry is a `risk` gap in the known-gaps list, so a NEW built-in without one fails the test. `builtin_manifest_data` returns the same document unvalidated; `builtin_manifest` raises `BuiltinManifestError` when a schema cannot be expressed in the format.

With it:

- the registry contract tests of PAI-ORCH-034 phase 5 (description floor, every parameter described, output declared, shared-contract consistency where a built-in and a device plugin share a capability family) run over built-ins too, with their own shrink-only known-gaps list (`tests/orchestration/test_builtin_contract.py`: it is under `tests/` because `plugin_registry/tests` must not import `pai`; it adds two gap kinds of its own, `risk` and `manifest`, see section 8);
- `test_builtin_quality.py` keeps the built-in-only rules (confirmation reason, handler result validated against `output=`);
- the admin Plugins tab and the planner's capability description can read one format (the admin switch is a follow-up, not part of this design).

## 5. Safety and Security

No capability, risk level, confirmation rule, switch or route changes. Risk in the generated manifest is READ from the security registry; a missing entry fails the build-time test instead of defaulting low. The snapshot test of registered capabilities and `tests/security/test_builtin_safety_consistency.py` must pass unchanged.

## 6. Testing

- `tests/orchestration/test_builtin_plugins.py` (registered capabilities snapshot) unchanged and passing.
- New: every family in `ALL_BUILTIN_PLUGINS` is imported from `<package>.plugin` (or `orchestration.builtins.*` for the core group); no `builtins.py` declares a `PLUGIN` any more; every service family has a README.
- New: `builtin_manifest` output validates against `manifest.schema.json` for every family; the phase 5 contract tests run over it.
- Full backend suite (`scripts/run_tests_parallel.py --only backend`), ratchets, bandit; old import paths still import.

## 7. Implementation Plan

| Step | Content | Status |
|---|---|---|
| 1 | Merge `textlist` into `dataops` (keep `pai.textlist` re-exports) | Done 2026-12-15: `textlist/render.py` -> `dataops/render.py`; `text.render_list` handler and schemas (`RENDER_OUTPUT`, `RENDER_PARAMETERS`) into `dataops/handlers.py`; family `text_render` declared as `RENDER_PLUGIN` in `dataops/plugin.py`; `tests/textlist` -> `tests/dataops/test_render_list.py`. `pai.textlist`, `.render`, `.builtins` re-export |
| 2 | Rename every service family's entry point to `plugin.py`, split handlers where needed, merge `agent`'s two files, add missing READMEs, move admin test capabilities | Done 2026-12-15: every service family has `plugin.py` (declaration, plus the catalog entry of a user-switched family) and `handlers.py` (the old `builtins.py` / `plugin.py` body: schemas, `build_*_capabilities`, handlers). `agent/plugin.py` holds the switch info and `PLUGIN`. READMEs added for `maps`, `notes`, `documents`, `websearch`, `text`, `dataops`. Old `<family>/builtins.py` re-export. Admin test capabilities stay (section 4.1) |
| 3 | `builtin_manifest` and the contract tests over built-ins with a known-gaps list | Done 2026-12-15 (`builtin_manifest`, `builtin_manifest_data`, `BuiltinManifestError`; `test_builtin_contract.py`, `builtin_contract_known_gaps.json`) |
| 4 | Update CLAUDE.md ("Built-in plugin declarations"), PAI-BIP-008 implementation references, COVERAGE.md for moved packages | Done 2026-12-15 (also the path mentions in PAI-LLM-005, PAI-AGT-001/004, PAI-BIP-003/004, PAI-ORCH-034, ISSUES.md) |

Built after PAI-ORCH-034 phases 2, 4 and 5 were merged, as one pure move-and-rename change: no capability id, parameter, output, risk level, switch or route changed; `tests/orchestration/test_builtin_plugins.py` and `tests/security/test_builtin_safety_consistency.py` pass unchanged. The only text changes inside moved code are a `ruff format` of the moved notes handler (one string's quote style) and module docstrings.

## 8. Known Limitations

- The re-exports in old modules are temporary and must be removed in a later cleanup.
- The admin Plugins tab still reads built-ins through its own path until a follow-up switches it to the generated manifest.
- The existing built-ins do not meet the full contract yet (`tests/orchestration/builtin_contract_known_gaps.json`, 74 of 85 capabilities at build time): 105 undescribed parameters, 21 descriptions under 60 characters, 57 capabilities without an explicit risk entry (they read the registry default, MEDIUM) and 21 whose schemas the manifest format cannot express (fields without `type`, arrays without `items`, `anyOf` points in `maps`), so 7 families (`assist`, `data_ops`, `text_render`, `agent`, `transfer`, `document`, `maps`) have no valid manifest yet. Fixing any of them changes a parameter or output text, so it is follow-up work, one family at a time (ISS-0352); the list may only shrink.
- Progress on ISS-0352 (2026-12-15, branch `fix/plugins-builtin-descriptions`): every built-in family except `maps` and `web_search` now describes every top-level parameter and has descriptions of at least 60 characters, written from what each handler does (limits, defaults, units, what the result holds). No id, parameter name, type, required list, output or handler changed. Families touched: `schedule`, `task`, `assist`, `agent`, `watch`, `transfer`, `notes`, `document`, `admin_test`.
- Schemas the manifest format cannot express are now documented exceptions, not gaps (option B, the format is not extended): `tests/orchestration/builtin_manifest_exceptions.json` names, per capability, every place the format rejects with its construct (`untyped-value`: a value of several JSON types, the format allows one `type`; `open-array`: an array whose items have no one shape, the format requires `items`) and the reason it stays untyped. Declaring a type there is not a description change: the planner reads these schemas (`result:` line) and checks every `$ref` path and type against them, so typing a field would refuse plans accepted today. 13 capabilities: `agent.status`, `calc.eval`, `data.select`, `document.create|write|extract_tables|index|query_table`, `text.render_list`, `transfer.send|stage|status|cancel`. The contract test checks the listed places are exactly the rejected ones, and validates each family's manifest without its exceptions (so `assist`, `agent`, `document` and `transfer` now have a checked manifest for their other capabilities). `calc.eval`'s `result` is in fact always a number; it stays untyped so a `$ref` of it into a text parameter keeps working (its output description still says "or text for a unit conversion", which is not what the code does: a separate output fix).
- Gaps left after this step (in-scope families): none. `maps` and `web_search` keep all their gaps for a later step (19 undescribed parameters, 4 short descriptions, 8 manifest, 17 risk).
- Risk part of ISS-0352 done 2026-12-15: every built-in outside `maps` / `web_search` has an explicit entry in `security/risk/registry.py` at the level it derived before (40 added, all MEDIUM; `tests/security/test_builtin_risk_entries.py`), so `risk` gaps went from 57 to 17 (all `maps` / `web_search`). `SecurityManager.confirmation_info_for` takes the higher of the manifest and registry risk, so when one of these asks (a tainted `notes.create`, say) the dialog badge reads MEDIUM instead of LOW; whether it asks and the approval scopes do not change (owner accepted). `test_risk_is_read_from_the_security_registry_never_from_the_family` now removes the `text.summarize` entry with `monkeypatch` to see the default come through.
- Progress on ISS-0352 (2026-12-15, branch `fix/plugins-maps-websearch-contract`): `maps` and `web_search` now meet the same bar. 19 parameters described (`limit` on all 7 searches and the 3 maps searches, `address`, `lat`, `lng`, `query`, `category`, `place_id`, `departure`, `by_route`, `zoom`) and 4 descriptions lengthened (`maps.reverse_geocode`, `web.search_news|images|videos`), written from the handlers and services: a `limit` defaults to and is capped by the admin's `max_results`, `departure` without an offset is read in the server's configured time zone (`app.timezone`, not the user's), and the news/images/videos descriptions now name the result fields the providers really add (`source`, `published`, `image_url`, `thumbnail`, `duration`; a video's channel arrives as `source`). The 8 `maps` manifest gaps are documented exceptions, all `untyped-value`: the place parameter (`origin`/`destination` of `get_directions|get_route_options|calculate_eta|calculate_distance`, `near` of `search_places`, `location` of `search_nearby|get_static_map`) is a `{lat, lng}` object OR an address as text (`MapsService.resolve` takes both), and `reverse_geocode`'s `place` is an object or null. No id, parameter name, type, required list, output or handler changed. Both families now have a checked manifest for their other capabilities.
- Gaps left after this step: only `risk` for the 17 `maps` / `web_search` capabilities (the other 40 got explicit entries, above). `tests/planning/live/builtin_catalog.json` (the live planner snapshot, regenerated with `scripts/export_planner_catalog.py`) still holds the old texts for these and the earlier families; it is only read by the opt-in live tests.
- ISS-0352 closed 2026-12-15 (`fix/security-maps-websearch-risk`): the 17 `maps` / `web_search` capabilities got explicit MEDIUM entries (the level they derived before, as in `DERIVED_BEFORE`), so `builtin_contract_known_gaps.json` is now empty: every built-in meets the contract or has a reasoned manifest exception. Their dialog badge, if one of them ever asks (`web.get_page_metadata` / `web.resolve_url` already had entries), reads MEDIUM.
- No built-in shares a capability id with a device plugin contract today (`plugin_registry/contracts`), so the shared-contract check over built-ins guards future overlaps only.

## 9. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-15 | Written and approved by the owner; build deferred until PAI-ORCH-034 phases 2, 4 and 5 are merged |
| 1.1 | 2026-12-15 | Built (all four steps); section 4.1 admin test decision, section 4.3 as-built details (signature takes the registered capabilities, `metadata`, risk lookup), section 8 known gaps |
| 1.3 | 2026-12-15 | ISS-0352 descriptions and manifest exceptions (all families except `maps`, `web_search`): every parameter described, every description at least 60 characters, `builtin_manifest_exceptions.json` for the 13 schemas kept untyped on purpose; section 8 |
| 1.4 | 2026-12-15 | Section 8: explicit risk entries for 40 built-ins (ISS-0352 risk part) |
| 1.5 | 2026-12-15 | ISS-0352 for `maps` and `web_search`: 19 parameters described, 4 descriptions lengthened, 8 maps schemas recorded as manifest exceptions (place = object or text; nullable `place`); only risk gaps remain; section 8 |
| 1.6 | 2026-12-15 | Section 8: explicit risk entries for the 17 `maps` / `web_search` built-ins; the known-gaps list is empty, ISS-0352 fixed |
| 1.7 | 2026-12-31 | The re-exports under the old names are removed: `pai/textlist` and `<family>/builtins.py` of seven families. Nothing in `src` used them |

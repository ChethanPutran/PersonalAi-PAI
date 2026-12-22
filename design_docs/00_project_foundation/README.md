# 00 Project foundation

| Field | Value |
|---|---|
| Document ID | PAI-FND-000 |
| Parent | [Design index](../INDEX.md) |
| Audit status | Audited 2026-12-11 (source and tests read; tests run) |
| Implementation status | Implemented (with dead/broken leftovers listed below) |

## Responsibilities

The base everything else stands on: the lifecycle and manager base classes and shared enums, configuration (YAML + admin overrides + `.env` secrets, strict validation, live reload),
the versioned prompt registry and the prompts themselves, versioning and release tooling, CI, and a few small utilities.

## Packages

| Package | Role |
|---|---|
| `src/pai/core/` | `Lifecycle` ABC, `_publish`/`_emit`, batch helpers (unused) |
| `src/pai/common/` | `Manager` base, wire/security enums, `TaskControls`, `provider.py` (see [PAI-BIP-007](../12_builtin_plugins/provider_contract.md)) |
| `src/pai/session/` | `SessionManager` (session factory wrapper) |
| `src/pai/config/` | `Config`, `SecretSettings`, strict loader, `settings_admin`, `reload` (`LIVE_GROUPS`), `model_registry` (overview; module 10 owns it), `models/*` per section |
| `packages/pai-prompts/` (`pai_prompts`) | standalone package: `PromptRegistry`, `PromptRegistryConfig`, generic prompt shrink engine ([pai_prompts_package](pai_prompts_package.md)) |
| `src/pai/prompts/` + `prompts/` | `PromptVersionTracker` (database), PAI's shrink steps, the `pai.prompts.registry` re-export; the prompt templates |
| `src/pai/utils/` | `sqlite_path`, `parse_structured`, `get_date` (the empty `errors.py` was deleted 2026-12-13) |
| `src/pai/models/` | unused, partly broken SQLAlchemy stubs |
| `pyproject.toml`, `.github/workflows/` | entry points, version source of truth, CI |

## Documents

| Document | ID | Design status | Implementation status |
|---|---|---|---|
| [configuration_system](configuration_system.md) | PAI-FND-001 | Approved (as built) | Implemented; Verified (`tests/config`, 21 passed) |
| [prompt_registry_and_versions](prompt_registry_and_versions.md) | PAI-FND-002 | Approved (as built) | Implemented; Verified (`tests/prompts`, 35 passed) |
| [lifecycle_and_manager_pattern](lifecycle_and_manager_pattern.md) | PAI-FND-003 | Approved (as built) | Implemented; batch helpers unused; no direct tests |
| [versioning_and_release_tooling](versioning_and_release_tooling.md) | PAI-FND-004 | Approved (as built) | Implemented (read, tooling not run) |
| [project_layout_and_tooling](project_layout_and_tooling.md) | PAI-FND-005 | Approved (as built) | Implemented; leftovers listed |
| [capability_map_status](capability_map_status.md) | PAI-FND-006 | Capability map status snapshot (moved from `docs/`; dated) | Snapshot | Not re-audited |
| [coding_standards_and_enforcement](coding_standards_and_enforcement.md) | PAI-FND-008 | Approved | Implemented; ruff ratchet and tests run, CI workflow not run on GitHub |
| [pai_prompts_package](pai_prompts_package.md) | PAI-FND-009 | Approved (as built) | Implemented; Verified (`packages/pai-prompts/tests`, `tests/prompts`) |

## Related ADRs

None specific. [ADR-0001](../99_architecture_decisions/ADR-0001-design-docs-vs-docs-folder.md) governs the documentation system itself.

## Tests run

```
.venv/bin/python -m pytest tests/common tests/utils tests/prompts tests/config -q -p no:cacheprovider
=> 204 passed, 6 warnings in 8.61s
```
`tests/utils/test_timezone.py` contributes no tests (a print script).

## CLAUDE.md claims checked (summary; details in each document)

| Claim | Result |
|---|---|
| Reload applies llm/voice/credits/history | Contradicted (stale): `web_search`, `maps`, `generation` are also live groups (`config/reload.py:30-38`) |
| Unknown config key anywhere is a startup error | Confirmed (`config/app.py`, `strict.py`, tests) |
| Layout lists prompts `chat/reply` v1.1.0 and `planning/goal_decomposition` v1.0.0 as current | Contradicted: v1.7.0 and v1.3.1; `agent/react` v1.2.0 and `admin/assistant` v1.1.0 exist |
| Frozen registry cache is locked at startup | Partly: lazy cache, two prompts preloaded under a different key |
| `Lifecycle` batch helpers `initialize_all`/`shutdown_all` | Defined but never called |
| `utils/` has an error hierarchy; `models/` are Pydantic API models | Contradicted: empty file / broken SQLAlchemy stubs |
| `tests/utils/test_timezone.py` in the always-runnable subset | Contradicted: it has no tests |
| `.venv/bin/pai` | Not present in this checkout's venv (stale editable install; needs `uv sync`) |

## Gaps and not audited

- `config/models/*.py` sections were skimmed for names, not field by field; `model_registry.py` only at overview level (module 10).
- `settings_admin.snapshot` / admin Settings UI and the `/system/settings`, `/system/reload` routes (module 09) not audited.
- Reload behaviour of each live group against a running server not exercised.
- Version tooling (`pai-sync-versions`, `pai-check-plugin-versions`) and its tests not run; CI workflow job graphs not audited line by line.
- Logging/tracing setup (`config/models/logging.py`, `tracing.py`) belongs to module 07.
- The whole test suite was not run (the 1660-test claim is unchecked).

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited; five documents written |
| 2026-12-22 | 1.1 | Added pai_prompts_package.md (PAI-FND-009) |

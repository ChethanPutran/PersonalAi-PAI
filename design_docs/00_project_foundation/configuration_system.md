# Configuration system

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-001 |
| Title | Configuration: YAML + overrides, secrets, strict validation, settings editor and live reload |
| Module | [00 Project foundation](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/config` 21 tests passed 2026-12-11 (part of `tests/common tests/utils tests/prompts tests/config`: 204 passed) |
| Created / Updated | 2026-12-11 / 2026-12-23 |
| Version | 1.5 |
| Related | [versioning_and_release_tooling](versioning_and_release_tooling.md), [docs/installation/configuration-and-secrets.md](../../docs/installation/configuration-and-secrets.md), module 09 API (not yet written: `/system/settings`, `/system/reload`), module 10 LLM (model registry, not yet written) |
| Implementation references | `src/pai/config/app.py` (`Config`, `SecretSettings`), `loader.py`, `strict.py`, `settings_admin.py`, `reload.py`, `model_registry.py` (overview only), `src/pai/config/models/*.py` |

## 2. Problem

A typo in a YAML key used to be silently ignored; secrets must stay out of YAML; admins edit settings from a panel; some settings should apply to a running server.

## 3. Current implementation

**Sources** (`Config.settings_customise_sources`, `app.py`): only `init_settings` and `YamlConfigSettingsSource(deep_merge=True)` over
`["config/config.yaml", "config/overrides.yaml"]` (paths relative to the working directory; later file wins per key, not per section). Environment and `.env` are deliberately
NOT sources for `Config`. `Config` has `extra="forbid"` at the top, and a `before` validator `_reject_unknown_settings` (strict) rejects unknown keys at any depth. Required top-level
sections with no default: `database`, `redis`, `event_bus`, `memory`, `llm_provider`, `executor`, `plugins`, `security`, `storage`, `logging`, `tracing`, `prompts`.

**Secrets** (`SecretSettings`, from `.env`, `extra="ignore"`, fields `repr=False`): database/redis/NATS/Neo4j/LLM/web-search/maps/generation keys,
`PAI_PROVISIONER_TOKEN`, and the required `SECURITY__JWT_SECRET` and `SECURITY__ENCRYPTION_KEY` (the second is reserved, nothing reads it yet). `Config.model_post_init`
copies Neo4j and LLM values into their sections, adds `DATABASE__PASSWORD` to a non-SQLite URL that has none, and reuses the LLM key for AIRouter voice when no voice key is set.
`SecretSettings` has fields for `aws_*` keys without a validation alias; `redis_password` etc. are optional.

**Loading**: `load_config()` is `lru_cache(maxsize=1)`; the server calls it once (`server/app.py`, `main.py`). The reload route uses an uncached `Config()` instead
(`api/routes/system.py:238`), so a reload sees new files.

**Strict check** (`strict.py`): walks the YAML against the pydantic JSON schema, accepting field names and aliases (`llm_provider.model` for `model_name`), skipping free-form maps
(`llm_routes`, `llm_pricing`, executor maps ...) and the `secrets` root; reports "did you mean" suggestions (difflib). `canonicalize` renames aliased keys to field names so YAML, overrides and
the admin panel agree. CLI: `pai-validate-config [files]` (defaults: config.yaml, overrides.yaml, models.yaml; placeholder secrets are injected so CI needs no `.env`; exit 1 on a problem).
CI runs it in `versions.yml:76`.

**Settings editor** (`settings_admin.py`): `apply_changes` refuses secrets (`is_secret_path`: names ending password/secret/token/api_key/private_key/_key), unknown paths and unknown nested keys, then validates base+overrides
with the real `Config`; `write_overrides` replaces `config/overrides.yaml` atomically (temp file, `os.replace`, mode 0644 on purpose because it holds no secrets), keeps `.bak`, and removes the file when empty. `config.yaml` is never rewritten.
`pending()` lists saved values that differ from the running ones.

**Live reload** (`reload.py`, `POST /system/reload`): `LIVE_GROUPS` (what can apply to a running server):

| Group | Paths | Applied by |
|---|---|---|
| `llm` | `llm_provider`, `llm_routes`, `llm_reasoning`, `llm_pricing`, `models_file` | `LLMRouter.reconfigure`, model registry reload and startup-style checks |
| `voice` | `voice` | `VoiceService.reload` |
| `credits` | `llm_cost.initial_credits_usd` | `CostTracker.set_initial_credits` |
| `history` | `admin.history_retention_days` | `AdminHistory.retention_days` |
| `web_search` | `web_search` | `WebSearchService.reconfigure` |
| `maps` | `maps` | `MapsService.reconfigure` |
| `generation` | `generation` | `GenerationService.reconfigure` |

Everything else is reported `restart_required`. The new config is loaded and validated first; a bad file returns `ok: false` and changes nothing; each group applies or reports `failed`; `running_settings`
moves only for what was applied. Adding a group = a `LIVE_GROUPS` entry plus a reloader in `_RELOADERS`.

**Model registry** (overview; module 10 owns it): `config/models.yaml` parsed by `model_registry.py` (`ModelRegistry`: llm, stt, tts, embeddings, decision; sizes like `33K`), feeding cost tracking, startup checks and the admin "Models & prices" table.

## 4. CLAUDE.md claims checked

| Claim | Result | Evidence |
|---|---|---|
| Reload applies models/routes/prices, `voice`, `llm_cost.initial_credits_usd`, `admin.history_retention_days` | **Contradicted (stale)**: also `web_search`, `maps`, `generation` | `reload.py:30-38` (and the module docstring at `reload.py:6-12` still lists only the first four). CLAUDE.md "Settings editor and reload" omits three groups |
| Unknown key anywhere is an error | Confirmed | `app.py` `_reject_unknown_settings`; `tests/config/test_config_yaml.py::test_config_validation_fails_loudly_on_an_unknown_setting`, `test_startup_refuses_a_typo_in_the_saved_admin_settings_too` |
| Secrets never saved from the admin panel | Confirmed | `settings_admin.apply_changes` |
| overrides.yaml deep-merged over config.yaml | Confirmed | `app.py` `YamlConfigSettingsSource(deep_merge=True)` |
| `pai-validate-config` checks the files without starting the server, CI runs it | Confirmed | `strict.py` `main`; `.github/workflows/versions.yml:76` |

## 5. Status with evidence

Implemented and verified by `.venv/bin/python -m pytest tests/config -q -p no:cacheprovider` (21 passed inside the foundation run: 204 passed, 6 warnings).

## 6. Known limitations

- `loader.py` logs with loguru using `%s` formatting (`logger.debug("Configuration loaded: %s", config)`): the placeholder is printed literally (harmless: it also keeps the config out of logs).
- Paths `config/config.yaml` and `config/overrides.yaml` are relative to the working directory, not the repo: a server started elsewhere silently loads no overrides (the file may not exist).
- `SeverConfig` is a typo in a public class name (`config/models/app.py`) used by `Config.server`.
- `reload.py` and CLAUDE.md say a reload "needs a restart for everything else"; the audit did not check each group's reloader against a running server (tests for reload live under `tests/server`/`tests/admin`, not run here).
- `tests/config` checks the shipped `config/config.yaml`, so a developer's local `overrides.yaml` can fail it.

## 7. Tests

`tests/config/test_config_yaml.py` (21): shipped files valid, typos with suggestions at any depth, aliases and free-form maps, editor and strict check agree, CLI exit codes, registry validation, canonicalisation.

`tests/server/test_api_docs_and_cors.py` (13): `api.docs` (setting, else development only) decides whether `/docs`, `/redoc`, `/openapi.json` exist and whether the home page links to them; CORS defaults to no origin, refuses `"*"` with credentials, and answers an unlisted origin's preflight without an allow header.

`tests/admin/js/settings_schema.test.mjs` (run against the real schema by `tests/admin/test_settings_ui_model.py`): the Settings page's form model, including the map-setting merge (`effective`, `deepMerge`) and the ISS-0415 regression.

## 8. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-12 | 1.1 | `PAI_OVERRIDES_FILE` (`pai/config/paths.py`) sets where admin settings are saved (default `config/overrides.yaml`; compose sets `/app/data/overrides.yaml`, the data volume, and the old file is copied once); the plugin package folder defaults to `./data/plugin_packages` | The backend (uid 1000) could not write the bind-mounted config and plugin_registry folders; the root `pai-fix-perms` job is gone (ISS-0219) |
| 2026-12-12 | 1.2 | `config/config-dev.yaml` (development settings, in git) is merged between config.yaml and the overrides when `PAI_CONFIG_EXTRA=config/config-dev.yaml` (compose.dev.yaml sets it); `settings_admin.load_base` merges the extra files so the Settings page shows their values as defaults; `pai-validate-config` always checks the file | Dev-only settings (local LLM, dev tools, remote provisioner, ...) were only in the untracked, admin-written overrides file |
| 2026-12-12 | 1.3 | `app.timezone` / `scheduler.timezone` accept any IANA name (was a 6-value enum); `pai.utils.timezone.configure_timezone` applies it to the process at start-up | Log times followed the container clock (UTC) (ISS-0221) |
| 2026-12-23 | 1.4 | Settings page: the value of a map setting (`llm_routes`, `llm_providers`, `llm_reasoning`, `web_search.quotas` ...) is config.yaml's map with the saved keys merged over it (`settings_model.effective` + `deepMerge`, the rule of `settings_admin.deep_merge`: dicts merge, lists and scalars replace), not the saved keys alone | Cause: `effective()` returned the overrides value of a map as the whole value, while the server deep-merges it over config.yaml, so a route only config.yaml defines (`memory_extract`) looked missing; the page's route check (`llmProblems`) then reported "every route needs a provider and a model" and kept Save disabled for every route edit. Saving from that view would also have written routes without it. Test: `tests/admin/js/settings_schema.test.mjs` (two tests, both fail on the old code) (ISS-0415) |
| 2026-12-23 | 1.5 | `api.docs` (true, false or null; default null = served only while `app.environment` is `development`): `pai.server.application.docs_routes` builds FastAPI with `docs_url`/`redoc_url`/`openapi_url` None when off (404), `/system/info` `documentation` follows it and the home page drops its API link. `api.cors.allow_origins` defaults to none (was `["*"]`) and `CORSConfig` refuses `"*"` together with `allow_credentials` | Production served Swagger UI, ReDoc and the full OpenAPI schema to anyone without a login; the CORS defaults, if config.yaml ever lost its list, made Starlette echo any origin with credentials (the login cookie). Test: `tests/server/test_api_docs_and_cors.py` (ISS-0417) |

# Several LLM providers, every model call on a named route

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-011 |
| Title | `llm_providers` (many named connections, local and remote) and `llm_routes` (every model call names a route; each route picks provider + model) |
| Module | [10 LLM and voice](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-16 |
| Last Updated | 2026-12-16 |
| Version | 1.0 |
| Related Documents | [PAI-LLM-001](llm_router_and_providers.md), [PAI-LLM-002](model_registry_and_pricing.md), [PAI-LLM-010](reasoning_levels.md), [configuration system](../00_project_foundation/configuration_system.md) |
| Related ADRs | none |
| Implementation References | `src/pai/common/enums/llm.py` (`LLMRouteName`), `src/pai/llm/routes.py` (route catalogue), `src/pai/config/models/llm.py` (`LLMProviderEntry`, `RouteTarget`), `src/pai/config/app.py` (`llm_providers`, `llm_routes`, legacy `llm_provider`), `src/pai/llm/router.py` (`LLMRouter.from_config`, `reconfigure_from`), `src/pai/config/reload.py`, `src/pai/api/routes/system.py` (`GET /system/llm/catalog`), admin `views/settings.js`, `config/config.yaml` |

## 2. Problem Statement

`llm_provider` was ONE block: a provider kind, one base URL, one key and one model. `llm_routes` mapped a role to a model
name on that same provider. So a local model and a hosted model could never be used side by side, and switching the
provider kind without also changing the base URL sent every hosted model name to the local vLLM (trace `0a63b445`,
2026-12-16: `deepseek/deepseek-v4-flash-0731` sent to a server that serves only `Qwen/Qwen3-32B-AWQ`, HTTP 404 on every
call). Route names were bare strings at the call sites (`"planner"`, `"chat"`, `"agent"`), only five were known to the
router, every planner step shared `"planner"`, and the ServerExecutor's `llm_reason` called with no route at all.

## 3. Goals and Non-Goals

### Goals
- `llm_providers`: any number of named providers (id -> kind, base URL, key variable, timeouts, defaults). Two of the
  same kind are allowed (two vLLM servers).
- `llm_routes`: every route names a provider id AND a model. Any configured provider may serve any route.
- One catalogue of routes in code (`LLMRouteName`); every model call in `src/pai` passes one of them (no string literal).
  Planner steps have their own routes.
- Every route has its own explicit default in `config/config.yaml` (owner decision 2026-12-16: no parent inheritance).
  A config missing a catalogued route, or naming an unknown provider, is refused at load and in Settings.
- Keys stay in `.env`: a provider names the variable (`api_key_env`, owner decision 2026-12-16); Settings shows only
  whether it is set.
- Admin Settings edits providers and every route (provider select + model); applied live by Reload system.
- Old configs (`llm_provider` + `llm_routes: {role: model}`) still load.

### Non-Goals
- Failover between providers on a route; per-user model choice; new provider kinds (ISS-0079).
- Voice STT/TTS and media generation settings (not chat completions; they keep their own blocks).

## 4. Design

### 4.1 Configuration

```yaml
llm_providers:
  airouter:                      # id: any [a-z0-9_-] name; the kind is a separate field
    kind: airouter               # openai | gemini | openrouter | airouter | kimi | local
    base_url: null               # null = the kind's own default endpoint
    api_key_env: null            # .env variable holding the key; null = LLM_PROVIDERS__AIROUTER__API_KEY (own per provider)
    temperature: 0.2
    max_tokens: 4096
    timeout: 60
  local:
    kind: local
    base_url: http://llm-server:8000/v1
    max_tokens: 32000
    thinking: false
    models: [Qwen/Qwen3-32B-AWQ]  # optional: names this server serves (model picker); a route may name any model
llm_routes:                      # EVERY route in the catalogue, each with provider + model
  default: {provider: airouter, model: alibaba/qwen3.7-flash}
  planner: {provider: airouter, model: alibaba/qwen3.7-flash}
  planner_outline: {provider: airouter, model: alibaba/qwen3.7-flash}
  ...
```

- `LLMProviderEntry` (per provider) carries what `LLMProviderConfig` carried minus the model, plus `kind`, `api_key_env`,
  `models`, `enabled`. `to_provider_config(id, api_key)` builds the unchanged `LLMProviderConfig` the provider classes take,
  so `provider.py` does not change.
- `RouteTarget{provider, model}`. A plain string route value is the legacy form (see 4.5).
- `Config` validation (after the merge of config.yaml + overrides.yaml + env): every `LLMRouteName` has an entry; every
  entry names an enabled provider; route keys outside the catalogue are refused (a typo is an error). Errors name the path.
- Keys: `Config.model_post_init` reads each provider's `api_key_env` from the process environment, then the `.env` file the
  settings already read (`python-dotenv`, a dependency of pydantic-settings). The value lands only on the runtime
  `LLMProviderConfig`, never in a dump, Settings or a trace.

### 4.2 Route catalogue (`LLMRouteName`, `pai/llm/routes.py`)

| Route | Used by | Needs tools |
|---|---|---|
| `default` | a call that passes no route (none in `src/pai` after this change; tests, tooling) | no |
| `planner` | `GoalDecomposer.decompose`, first plan (and its truncation retry) | yes |
| `planner_correction` | decompose with `plan_feedback` (re-plan after the verifier/coverage refused a plan) | yes |
| `planner_next_stage` | decompose with `stage_results` (staged planning, stage 2+) | yes |
| `planner_recovery` | decompose with `recovery` (replan after a failed step) | yes |
| `planner_explore` | looking around after a reading step failed (PAI-ORCH-038) | yes |
| `planner_outline` | hierarchical strategy outline call | yes |
| `planner_expand` | decompose with the hierarchical expand key (the detailed steps of one outline milestone) | yes |
| `planner_script` | writing a plan as a Python script, corrections included (PAI-ORCH-044) | no |
| `planner_capability_select` | `LLMCapabilitySelector` (capability retrieval, `llm`/`hybrid`) | no |
| `chat` | reply composition (`chat.reply`, streaming, voice replies) | no |
| `chat_router` | `FastRouter` CHAT/ACT classifier | no |
| `chat_summary` | conversation summary (`memory/summary.py`) | no |
| `agent` | ReAct agents | yes |
| `vision` | `image.describe`, OCR with the vision engine | no |
| `tool_text` | `text.summarize`, `document.summarize`/`ask` (model over untrusted data) | no |
| `tool_reason` | `ServerExecutor` `llm_reason` | no |
| `admin_ai` | admin Ask AI | yes |
| `admin_code_review` | dev code review | no |

Each entry has a description and group (shown in Settings) and `needs_tools` (startup registry check: the model must
support tools). A future planner step (requirements checklist, PAI-ORCH-035 phase C; plan verification by a model)
adds its route here and to config.yaml in the same change. The old `orchestration.capability_selector_route` and
`context.summary.route` stay accepted: when set they name the route to use instead of the catalogue one.

### 4.3 Router

- `LLMRouter.from_config(providers, routes, ...)` builds one `LLMProvider` per enabled provider id that a route uses
  (unused providers are built only if their key is present: an unused hosted provider without a key does not block a
  local-only setup), keyed by id; routes map name -> `ModelRoute(provider_id, model)`; `None` route = `default`.
- Kind-dependent behaviour (`reasoning_effort` only on airouter, the thinking switch and JSON schema only on local)
  looks up the KIND of the route's provider id (`_kinds`), not the id.
- `reconfigure_from(...)` builds every provider first and swaps all at once (a missing key for a used provider leaves the
  router unchanged and the reload reports the error). The old `LLMRouter(default_config=...)` constructor and
  `reconfigure(default_config, routes={role: model})` still work (one provider, id = kind).
- Traces keep `provider` = provider id and add `provider_kind`.

### 4.4 Admin Settings

- `GET /system/llm/catalog` (admin): routes (name, group, description, needs_tools), kinds (name, default base URL,
  needs a key), per provider `api_key_env` and `key_set` (bool; never the value).
- `llm_providers`: a list editor (id, kind, base URL, key variable + set/missing chip, thinking, max tokens, timeout,
  temperature, models), add/remove. Removing a provider a route uses is shown as a validation error before save.
- `llm_routes`: every catalogue route, grouped, each a provider select + model combo (suggestions: `models.yaml`
  rows of that kind + the provider's `models`). The `local` preset's hard-coded URL/model moves to the catalogue answer.

### 4.5 Backward compatibility

- `llm_provider` (old block) is still accepted: it becomes the provider with id = its kind (merged over a same-id entry),
  its `model` fills `llm_routes.default` when that is missing, and its key is still `LLM_PROVIDER__API_KEY` (deprecated, warned at startup; ISS-0368).
- A string route value means "this model on the legacy provider" (or on the only provider when there is one); otherwise
  it is an error naming the route.
- Settings saves only the new shape and removes `llm_provider` from overrides.yaml when it saves `llm_providers`.

## 5. Error handling, security, observability

- Wrong provider/route = config error at load and in Settings, not a 404 at run time.
- Secrets never leave `.env`: `api_key_env` is a NAME; `strip_secrets` already drops `api_key`.
- Usage ledger and traces: `route` = catalogue name (per-route usage gets finer: planner steps are separated).

## 6. Tests

- `tests/llm/test_llm_providers_config.py`: parsing, validation errors, legacy conversion, key from env name.
- `tests/llm/test_router_multi_provider.py`: two providers, routes to each, kind lookup for reasoning/schema,
  reconfigure all-or-nothing.
- `tests/llm/test_route_catalogue.py`: config.yaml covers the catalogue; no `route="..."` string literal in `src/pai`;
  every planner context picks its route.
- Existing: `tests/admin/test_reload.py`, `tests/llm`, `tests/config/test_config_yaml.py`, JS settings tests.

## 7. Known Limitations

- Prices are per model name; the same model name on two providers shares a `models.yaml` price unless the provider sets
  `cost_per_million_*` (used when the model has no entry).
- No failover between providers on a route.
- `LLM_PROVIDER__API_KEY` is still read, as a deprecated fallback, by the `airouter` provider (no `api_key_env`, own
  variable unset) and by a provider converted from the old `llm_provider` block; it logs a warning once per provider and
  Settings shows "key from the shared ...". Remove the fallback once deployments have moved their key (ISS-0368).

## 8. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-16 | 1.0 | Created (feature request after trace `0a63b445`). |
| 2026-12-17 | 1.1 | Bugfix ISS-0368, every provider reads its own key. **Cause:** `config.yaml` pointed `airouter`'s `api_key_env` at the shared `LLM_PROVIDER__API_KEY`, and the docs told local-vLLM users to put their vLLM key in the same variable, so the vLLM key reached AIRouter (HTTP 401 "Missing or invalid API key" on every chat). **Change:** `airouter` uses its default `LLM_PROVIDERS__AIROUTER__API_KEY`, `local` its `LLM_PROVIDERS__LOCAL__API_KEY` (optional, none = no `Authorization` header); `Config.llm_api_key` reads only the provider's own variable, with the deprecated, warned fallback above (`LLMProviderEntry.legacy_key_fallback`), never for another provider; the catalog adds `key_from_legacy`; AIRouter speech reuses the airouter provider's own key; `pai-code-review` falls back to `LLM_PROVIDERS__LOCAL__API_KEY`. **Tests:** `tests/llm/test_llm_provider_own_keys.py` (own variable wins, no cross-provider leak, legacy fallback + one warning, local without key sends no header, speech key source), `tests/admin/test_llm_catalog_api.py`, `tests/voice/providers/test_airouter_speech.py`. |

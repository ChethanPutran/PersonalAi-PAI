# CLAUDE.md — Personal AI Agent (PAI)

## Project Overview

**PAI** is a distributed personal AI runtime that accepts natural-language goals, decomposes them into a dependency graph of tasks (via LLM), and executes them across connected devices (Android, Linux desktop, server). It runs as a FastAPI server backend with a Flutter mobile/desktop frontend.

---

## Commands

```bash
# Install dependencies
uv sync

# Run the server
.venv/bin/pai
# or
.venv/bin/uvicorn pai.server.app:create_app --factory --reload
# (`pai-server` / `pai-device` is the DEVICE AGENT entry point, not the API)

# Device agent tests (separate package, `device/`)
.venv/bin/python -m pytest device/tests -q

# Run all tests (use the venv python)
.venv/bin/python -m pytest tests/ -q

# Run the tests of the side(s) you changed, FASTER: backend = one pytest process per test directory, several at a time
# (tests/leaks last and alone); frontend = one `flutter test` (goldens skipped as in CI). Auto-detects from your diff against
# origin/main (same rules as the CI `changes` job; docs only = nothing). --all = both sides (use it before merging API-shape
# changes), --only backend|frontend, --list = say what would run, add -j N, --skip-leaks, --frontend-jobs N, or list directories.
.venv/bin/python scripts/run_tests_parallel.py

# Run specific test directories
.venv/bin/python -m pytest tests/prompts/ tests/security/ -q

# Validate plugin manifests (takes the registry path as an argument)
.venv/bin/pai-validate-manifests plugin_registry/plugins
```

> **Note:** `python` is not directly available — always use `.venv/bin/python` or `.venv/bin/pytest`.

---

## Coding standards (read `AGENTS.md` first)

`AGENTS.md` (repo root) is the mandatory rule set for every coding agent, Claude Code included; follow it as if it were written
here. Detail and examples: `docs/developer_guides/coding_standards.md`. Nested `AGENTS.md` files (`device/`, `frontend/`, `tests/`,
`prompts/`, `plugin_registry/`) add module rules and win where more specific. In short, for new and changed code:

- Pydantic models (not dicts) for data crossing a module/process/network boundary; `StrEnum` for fixed states, kinds and event
  names (compare members, not literals); named constants or config fields instead of repeated strings and magic numbers.
- Type annotations on every parameter and return (`X | None`, `list[str]`; no `Optional`/`List`); `Any` only with a reason.
- Module, class and public-function docstrings; comments explain WHY. loguru (`from loguru import logger`), never `print()`
  outside CLIs; specific exceptions, `raise ... from err`, no silent `except`.
- Respect the boundaries below (`device/` never imports `pai`; capability calls only through `execute_action`; memory writes only
  through `MemoryGuard`).
- **Existing code is not cleaned up as a side effect.** Violations already in the repo are tolerated by a ratchet
  (`scripts/lint_baseline/`): new findings fail, fixing never does. Do not suppress a finding (`# noqa`, `# type: ignore`,
  `--allow-growth`) to get past it.

```bash
uv sync --group dev && git config core.hooksPath .githooks     # once per clone (ruff, mypy, pre-commit hook)
.venv/bin/python scripts/lint_ratchet.py ruff                  # lint: no new findings (seconds)
.venv/bin/python scripts/lint_ratchet.py ruff --files <files>  # only your files
.venv/bin/python scripts/lint_ratchet.py format-new --base origin/main   # NEW files are `ruff format`-ed
.venv/bin/python scripts/lint_ratchet.py mypy                  # strict types: no new findings (about 2.5 min)
.venv/bin/python scripts/lint_ratchet.py ruff --update         # lock in fewer findings after you fixed some
```

---

## Architecture

```
User Goal (text/voice)
    ↓
Planner                 — LLM writes the plan: a short script by default (`planning/script/`), or JSON (GoalDecomposer)
                          as the fallback → List[TaskSpec] (DAG)
    ↓
PlanVerifier            — Validates all capabilities exist and params match schema
    ↓
TaskOrchestrator        — Central hub: owns context, task runner, event bus
    ├── AuthorizationManager    — JWT → user permissions → policy engine
    ├── CapabilityRouter        — Maps TaskSpec.capability → executor
    ├── DeviceSelector          — Picks best connected device for the capability
    ├── TaskRunner              — Runs the DAG respecting depends_on
    └── MemoryManager           — Recalls prior interactions for context
         ↓
ExecutorManager
    ├── DeviceExecutor      — WebSocket invoke/result frames to mobile/desktop
    ├── ServerExecutor      — Backend-only tasks. Dispatches on the capability id: `llm_reason` runs, `search` fails pointing at `web_search`, any other capability FAILS (no_handler_for_capability)
    └── BuiltinExecutor     — System capabilities (chat.reply, task CRUD, schedules)
```

**Core principle:** The device that *receives* a request does not have to *execute* it. A goal received on the phone may be executed by the desktop.

**Where a plugin runs** (`CapabilityRouter._executor_for`): a plugin with a downloadable artifact runs on a DEVICE through
`DeviceExecutor`, whatever its `runtime.kind`. `runtime.kind: server` means "a server-type device" (`pai-device`,
`deviceTypes: [server]`): `browser_linux`, `files_server`. Only built-in plugins (`builtin=True`, e.g. `agent`) are
served by the backend itself. The backend never imports a plugin artifact.


---

## Project Layout

```
src/pai/
  api/              — FastAPI routes, middleware, dependencies
  agent/            — Long-running ReAct agents: runtime, loop, tools, events (see its README)
  agents/           — BaseAgent, ConversationAgent, ProductivityAgent (older stubs)
  chat_deletion/    — Deleting a chat with everything that came from it (see its README)
  common/           — Shared enums, constants, base Manager class
  config/           — Pydantic config models + YAML/env loader
  core/             — Lifecycle protocol and its guards (`require_initialized`, `require_conforms`)
  devices/          — Device registry, WebSocket connections, capabilities
  event_bus/        — PAI's event names (`EventType`) and the per-user task event log; the bus itself is `pai_bus`
  executors/        — DeviceExecutor, ServerExecutor, BuiltinExecutor, McpExecutor (connected services), Scheduler
  integrations/     — Outside services over MCP: connector files (`connectors/*.yaml`), see its README (in progress)
  llm/              — LLMRouter, provider implementations (openai, gemini, openrouter, airouter, kimi, local; there is no Anthropic provider)
  memory/           — EpisodicMemory, LongTermMemory, KnowledgeGraph, ShortTermMemory
  models/           — Shared Pydantic API models
  notifications/    — Firebase push notifications
  observability/    — PAI's side of tracing: `profile.py` (PAI's rules for pai_trace), views, device frames, trace chains, health, resources
  orchestration/    — TaskOrchestrator (being split, PAI-ORCH-037: put new behaviour in its own module), CapabilityRouter, TaskRunner, DAGScheduler
  planning/         — GoalDecomposer, PlanVerifier, DAGScheduler, models
  plugins/          — PluginManager, PluginRegistry, manifest parsing/validation
  prompts/          — PromptVersionTracker (DB), PAI's shrink steps; the registry itself is the `pai-prompts` package
  scheduler/        — SchedulerService (cron, interval, one-shot)
  security/         — SecurityManager, JWT auth, PromptGuard, PluginGuard, AuditLogger
  server/           — FastAPI app factory, lifespan, shutdown (backend only)
  session/          — AsyncSession management
  skills/           — Step-by-step processes a user saves and runs by name (`/run`, see its README)
  storage/          — SQLAlchemy ORM models, async database, repositories
  tasks/            — TaskManager, state machine, TaskStore
  utils/            — Timezone, structured-text parsing, sqlite path helpers (no shared error hierarchy: exceptions live in their modules)

packages/pai-trace/   — SEPARATE installable package `pai-trace` (import name `pai_trace`, uv workspace member): the tracer
                      (JSONL traces, no OpenTelemetry), trace store, redaction, sensitive masking, code refs, loguru setup.
                      Imports NOTHING from `pai` (a test fails if it does); depends on loguru + pydantic only. PAI imports
                      it as `pai_trace.*`; app-specific rules (capability masks, `pai_enr_`, `src/pai` code root) are set by
                      `pai.observability.profile.install_pai_tracing()`. Tests: `packages/pai-trace/tests`. Design PAI-OBS-011
packages/pai-prompts/ — SEPARATE installable package `pai-prompts` (import name `pai_prompts`, uv workspace member): the
                      prompt registry (`PromptRegistry`, `PromptRegistryConfig`) and the generic prompt shrink engine.
                      Imports NOTHING from `pai` (a test fails if it does); depends on jinja2 + pyyaml + pydantic. PAI
                      imports `pai_prompts.*`; `pai.prompts` keeps the DB tracker, PAI's shrink steps and a
                      `pai.prompts.registry` re-export. Tests: `packages/pai-prompts/tests`. Design PAI-FND-009

packages/pai-providers/ — SEPARATE installable package `pai-providers` (import name `pai_providers`, uv workspace member): the
                      `ServiceProvider` contract, `ProviderError` / failure kinds, readiness, `ProviderChain` (failover, circuit
                      breaker, budget), `QuotaLedger` allowances, probes. Imports NOTHING from `pai`; depends on pai-trace,
                      pydantic, httpx, loguru. PAI's `.env` key naming is `pai.common.provider.ServiceProvider` (subclass every
                      PAI provider uses); everything else is imported from `pai_providers`. Tests: `packages/pai-providers/tests`. Design PAI-BIP-011

packages/pai-code-review/ — SEPARATE installable package `pai-code-review` (import name `pai_code_review`, uv workspace member):
                      the code review engine (discover, chunk, review, quote check, verify, report, resume) and the
                      `pai-code-review` command. Standard library only, imports NOTHING from `pai` (a test fails if it does).
                      PAI's wiring stays in `src/pai/code_review/service.py` + `api/routes/dev_code_review.py`, importing
                      `pai_code_review.*`. Tests: `packages/pai-code-review/tests`. Design PAI-OBS-013

packages/pai-bus/     — SEPARATE installable package `pai-bus` (import name `pai_bus`, uv workspace member): the async
                      pub/sub `EventBus` (local queue, `prefix.*` / `*` subscriptions, optional NATS), `Event`,
                      `EventBusConfig` (re-exported by `pai.config.models.event_bus`). Imports NOTHING from `pai`; depends
                      on pydantic + pai-trace; `nats-py` is the extra `pai-bus[nats]` (PAI installs it). Event names are
                      any string: PAI's stay in `pai.event_bus.events.EventType`. Tests: `packages/pai-bus/tests`. Design PAI-COM-012

packages/pai-causal/  — SEPARATE installable package `pai-causal` (import name `pai_causal`, uv workspace member): causal graph
                      builder driven by a `TraceSchema` (documented `DEFAULT_SCHEMA`), root-cause analyzer driven by a
                      `RuleSet`, compare, patterns, proposal ledger, bounded views. Depends on pai-trace only (stdlib
                      otherwise); imports NOTHING from `pai` (a test fails if it does). PAI's schema, rules, router replay
                      and proposals stay in `src/pai/causal/`. Tests: `packages/pai-causal/tests`. Design PAI-OBS-012

device/               — SEPARATE installable package `pai-device` (import name `pai_device`): the device agent
  src/pai_device/   — agent/, transport (HTTP/WS client), plugins, config, cli, _entry. Imports NOTHING from `pai` (the backend imports `pai_device` only for the optional embedded agent, `pai.agent_runtime`);
                      it only speaks the backend's public API. Install it alone on a device: `pip install ./device`
  src/pai_update/   — the signed-update client library shipped in the same package (the backend imports it too: `pai.updates`)
  tests/            — device tests (run with the device package alone)

skills/                — Built-in skills, one folder each (`SKILL.md` + `steps.yaml`), read by `src/pai/skills/files.py`

prompts/
  chat/reply/       — versioned, current v1.10.0 (see its _meta.yaml)
  planning/goal_decomposition/  — versioned, current v1.3.27
  agent/react/      — versioned, current v1.4.0
  admin/assistant/  — versioned, current v1.2.0

frontend/
  lib/
    ui/             — Flutter screens: chat, devices, plugins, tasks, schedules, auth
    models/         — Dart data models
    services/       — API client, state management
  android/          — Android-specific build + Kotlin native plugin system
  linux/            — Linux desktop entry

tests/                 (one folder per area; no test files at the top level)
  admin/ agent/ chat/ common/ consent/ llm/ memory/ native/ orchestration/ planning/ plugins/
  prompts/          — Prompt rendering tests (always runnable, no external deps)
  scheduler/ security/ server/ storage/ task_events/ tasks/ utils/ voice/
  security/         — LLM guard / prompt injection tests
  integration/      — Full orchestration flow (require DB)
  leaks/            — Memory-growth / resource-leak checks
  conftest.py       — Shared fixtures (in-memory SQLite `session_factory`, ...)

config/
  config.yaml       — Root configuration (every key must match a field in src/pai/config/: `pai-validate-config`)
  models.yaml       — Model registry: capabilities + prices (see "Models and prices")
  overrides.yaml    — Written by the admin panel (Settings); merged OVER config.yaml at startup. Gitignored; delete a key to fall back
```

---

## Key Abstractions

### Lifecycle Protocol (`src/pai/core/lifecycle.py`)
Every long-lived component implements:
```python
async def initialize(self) -> None: ...
async def shutdown(self) -> None: ...
def is_initialized(self) -> bool: ...
```
The orchestrator starts and stops its components itself (`TaskOrchestrator.initialize`, reverse-order rollback); `require_initialized` / `require_conforms` are guards only. The old `initialize_all` / `shutdown_all` helpers were removed (nothing called them).

### Manager Pattern (`src/pai/common/manager.py`)
All managers inherit `Manager(Lifecycle)`:
- Automatic session factory and event bus integration
- Owns sub-managers (composition)
- `_on_initialize()` / `_on_shutdown()` hooks

### TaskSpec (`src/pai/planning/models.py`)
The currency between planner and executor:
```python
TaskSpec(
    id="task_1",
    capability="notification.send",   # must match a registered capability id
    parameters={"title": "...", "message": "..."},
    depends_on=["task_0"],            # DAG edges
    requires_confirmation=False,      # from capability manifest, not LLM output
)
```

### Capabilities
A capability is a named, schema-described action a device/server can perform. Registered via plugin manifests. The special sentinel `"chat.reply"` is always available and handled by `BuiltinExecutor`.

### Prompt Registry (`packages/pai-prompts/src/pai_prompts/registry.py`, also importable as `pai.prompts.registry`)
- Loads versioned Jinja2 templates from `prompts/<id.replace('.','/')>/<version>.j2`
- Constructor takes `PromptRegistryConfig`, not `Path` — use `PromptRegistryConfig(root="prompts", frozen=True)`
- Templates use `StrictUndefined` — missing variables raise `ValueError` immediately
- `_meta.yaml` declares: `current`, `variables`, `versions`

### PromptGuard (`src/pai/security/llm_guard.py`)
Wraps every LLM call: inspects request (memory/history blocks) for injection, sanitizes response. Mode: `off | warn | sanitize | reject`.

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Framework | FastAPI 0.110 + Uvicorn |
| Language | Python 3.12 |
| Database | SQLAlchemy 2.0 + asyncpg: PostgreSQL (`pai-database` container, default in config.yaml); SQLite still supported (aiosqlite) |
| LLM | OpenAI / Gemini / OpenRouter / AIRouter / Kimi / local (router selects; no Anthropic provider) |
| Vector DB | ChromaDB 0.5 + Sentence Transformers |
| Knowledge Graph | Neo4j 5.22 |
| Pub/Sub | asyncio queue + optional NATS (`pai-bus` package) |
| Config | Pydantic v2 + pydantic-settings |
| Logging | Loguru |
| Tracing | Custom tracer (`pai-trace` package), JSONL files under `data/traces/` (not OpenTelemetry) |
| Auth | PyJWT |
| Frontend | Flutter (Dart) |
| Android native | Kotlin + JNI (C++ plugin ABI bridge) |
| Package manager | uv |

---

## Configuration

Main config: `config/config.yaml`; settings saved from the admin panel go to `config/overrides.yaml` (deep-merged over it); secrets stay in `.env`. An unknown key anywhere is an error at startup (`pai-validate-config` checks the files without starting the server).

Key env vars (`.env` or environment):
```
DATABASE__URL=postgresql+asyncpg://pai@pai-database:5432/pai   # password comes from DATABASE__PASSWORD
DATABASE__PASSWORD=...
LLM_PROVIDERS__AIROUTER__API_KEY=sk-...  # the airouter provider's own key
LLM_PROVIDERS__LOCAL__API_KEY=...        # optional: only if the local vLLM server has --api-key (none = no Authorization header)
LLM_PROVIDERS__<ID>__API_KEY=...         # every llm_providers entry reads ONLY its own variable (or the one its api_key_env names)
# LLM_PROVIDER__API_KEY (deprecated, shared): read only by `airouter` while its own variable is unset, and by a provider
# converted from the old llm_provider block, each with a startup warning (ISS-0368)

# Optional services
NATS__URL=nats://localhost:4222
NEO4J__URL=bolt://localhost:7687        # compose sets bolt://pai-neo4j:7687 for the backend (the pai-neo4j service)
NEO4J__USERNAME=neo4j
NEO4J__PASSWORD=...                     # REQUIRED by compose (pai-neo4j, 8+ chars); stored by Neo4j on the volume's first start

# Embedded device agent (optional; currently DISABLED: the startup block in server/lifespan.py is commented out)
PAI_EMBED_AGENT=true
PAI_BACKEND_URL=http://localhost:8000
PAI_EMAIL=user@example.com
PAI_PASSWORD=...
```

---

### Main database (PostgreSQL)

- The main DB is PostgreSQL in the `pai-database` container (`docker/Dockerfile.database`, service in `compose.yaml`, `compose.dev.yaml`, `docker/docker-compose.yml`, volume `pai-db-data`, not published on the host). `DATABASE__PASSWORD` (.env) is both the container's password and appended to `database.url` at startup (`Config.model_post_init`). `database.backend` is derived from the URL scheme (`DatabaseConfig`), so only the URL decides.
- Schema: `create_all` + `storage/migrations.py` (`upgrade_schema`, add-column, SQLite or PostgreSQL). The memory stores (`long_term.db`, `episodic.db`) stay SQLite.
- One-time copy of an old SQLite file: stop the backend, copy `pai.db` out of the data volume, then `python -m pai.storage.sqlite_to_postgres --source <copy> [--force]` inside the backend image on the compose network (`pai-migrate-sqlite-to-postgres`). One transaction, sequences reset, counts checked.
- Admin panel: Resources page has a Database card (`GET /admin/database`, `Database.health()`: reachable, round trip, version, size, connections, pool) with a "Database admin" button to `database.admin_url` (Adminer, container `pai-database-admin`, host port `DATABASE_ADMIN_PORT` default 8082, localhost only).
- SQLite without Docker: `DATABASE__URL=sqlite+aiosqlite:///./data/pai.db`.

### Settings editor and reload (admin panel)

- **Settings** (admin panel) edits every setting from the Config schema: enums are dropdowns, each field shows its default, secrets are locked. Edits are validated with the real `Config` model, then saved to `config/overrides.yaml` (never `config.yaml`); `PUT /system/settings`. Secrets (API keys, passwords, JWT secret) live in `.env` and are never shown or saved here. The orchestration section is grouped by topic (`config/models/orchestration_layout.py`): a group may borrow a setting of another section by its whole path (moved on the page only, its path stays), and `OrchestratorConfig` lists its fields in the same order; a test fails when a new setting has no group.
- **Reload system** (`POST /system/reload`, `pai.config.reload`) applies saved settings to the RUNNING server without a restart and without touching the admin session: models/providers/routes/prices (`llm_providers`, `llm_routes`, `llm_pricing`, `models_file`), `voice`, `web_search`, `maps`, `generation`, `llm_cost.initial_credits_usd`, `admin.history_retention_days`, how the planner's tools are chosen (`orchestration.capability_*`). Everything else is reported as needing a restart. To make another setting reloadable, add a group to `LIVE_GROUPS` and a reloader in `pai/config/reload.py` (swap the live object; never half-apply).
- An unknown key anywhere in the YAML is an error (`pai.config.strict`): `pai-validate-config` checks the files, CI runs it. Aliased keys (e.g. the old `llm_provider.model` = `model_name`) are accepted but shown under the field name.

### LLM providers and routes (`llm_providers`, `llm_routes`; design PAI-LLM-011)

- `llm_providers` is a map id -> provider: a CONNECTION (`kind` openai|gemini|openrouter|airouter|kimi|local, `base_url` (null = the kind's
  default), `api_key_env` (the NAME of the .env variable; default `LLM_PROVIDERS__<ID>__API_KEY`; the key never goes in YAML or Settings),
  `models` (picker suggestions), timeouts, retries, `thinking`), not a model. A provider reads ONLY its own key variable, never
  another's (ISS-0368: one shared `LLM_PROVIDER__API_KEY` sent the vLLM key to AIRouter); the shared variable is a deprecated,
  warned fallback for `airouter` (no `api_key_env`, own variable unset) and a converted `llm_provider` block only
  (`LLMProviderEntry.legacy_key_fallback`, `Config.llm_api_key`); Settings shows "key from the shared ..." for it
  (`key_from_legacy` in the catalog). AIRouter speech reuses the airouter provider's own key (`llm_key_for_kind`). Any number, local and hosted side by side, two of one kind fine.
- `llm_routes` holds EVERY route of the catalogue (`pai.common.enums.llm.LLMRouteName`, specs in `pai/llm/routes.py`) as `{provider, model}`;
  `config/config.yaml` has a default for each (owner decision: no inheritance between routes). A missing route, an unknown route or a route on
  an unknown/disabled provider is refused at load and in Settings. Planner steps have their own routes (`planner`, `planner_correction`,
  `planner_next_stage`, `planner_recovery`, `planner_outline`, `planner_expand`, `planner_capability_select`; `goal_decomposer.planner_route`
  picks from the context), as do chat (`chat`, `chat_router`, `chat_summary`), `agent`, `vision`, `tool_text`, `tool_reason`, `admin_ai`,
  `admin_code_review` and `default` (a call with no route). Every model call passes an `LLMRouteName` member: a `route="..."` literal fails
  `tests/llm/test_llm_providers_and_routes.py`. A new model call = a new catalogue entry + a config.yaml default in the same change.
- `LLMRouter(providers=, routes=, key_envs=)` (`config_router_inputs(config)`) builds one provider per id; kind-specific fields (reasoning
  effort on airouter, thinking switch and JSON schema on local) follow `router.kind_of(id)`. A used provider without its key fails the
  build/reload with the variable's name; an unused one is skipped. Reload builds everything first, then swaps.
- The old `llm_provider` block and plain-string routes still load (`config/models/llm.convert_legacy_llm`: the block becomes the provider
  `<kind>` and the `default` route); Settings hides it and drops it from overrides.yaml when providers or routes are saved.
- Admin: Settings -> llm_providers (cards, key set/missing chip) and llm_routes (every route: provider select + model);
  `GET /system/llm/catalog` (routes, kinds with default URL, key status). Tests: `.venv/bin/python -m pytest tests/llm/test_llm_providers_and_routes.py tests/admin/test_llm_catalog_api.py tests/admin/test_reload.py -q`; `node --test tests/admin/js/llm_settings_model.test.mjs`.

### App looks: `appearance.look` (quiet | hud)

- The Flutter app and the user web pages have two looks (PAI-FE-011, `design_docs/13_frontend/ui_redesign.md`): `quiet` (default, the 2026-12 redesign) and `hud` (the original sci-fi look, kept unchanged). The server picks one: `appearance.look` (reloadable, admin Settings), served at the public `GET /api/v1/appearance` and stamped as `data-look` on the web pages' `<html>` (`pai.appearance`). The app's `AppearanceService` (`frontend/lib/appearance/`) reads it at start, on resume and after a server change, and keeps the last answer.
- Widgets never branch on the look by name: they read `context.design` (`PaiDesign` theme extension: surfaces, hairlines, radii, shadows, `brackets`, `uppercaseLabels`, `ambientBackdrop`) and `context.pai` (palette, look-aware). Motion durations/curves come from `PaiMotion` and stop when the platform asks for reduced motion. A new widget must render in BOTH looks: `flutter test test/ui/looks_test.dart` builds every main screen in both, dark and light. `pumpHud(..., look:)` defaults to `hud` so the existing goldens keep showing the HUD look.

### Models and prices: `config/models.yaml`

The model registry (`src/pai/config/model_registry.py`) is the one place for which models exist, what they can do
(`tool_use`, `reasoning`, `vision`, context) and what they cost: `llm[]` (USD per million tokens), `speech.stt[]`
(`per_minute_cost`), `speech.tts[]` (`per_1k_chars_cost`), `embeddings[]`, `decision[]`. It feeds LLM and voice cost
tracking (`llm_pricing` in config.yaml overrides a price; `voice.speech_to_text.airouter.cost_per_minute_usd` / `voice.text_to_speech.airouter.cost_per_1k_chars_usd: null` = take it from the registry),
a startup check that configured models exist and that the planner/agent models support tools, and the admin
"Models & prices" table (`GET /system/models`). A model missing from the file still works: its cost is whatever the
provider reports, else unknown.

### Per-user LLM usage and limits

- Every LLM call is attributed to the user who caused it (`CostTracker.current_user`, set by `TaskOrchestrator.run` and the agent supervisor). Totals are per calendar month (UTC) and survive restarts through the JSONL ledger.
- An admin sets an account's monthly limit in USD (`PUT /system/users/{id}/usage-limit`, null = clear; stored in `users.usage_limit_usd`). `llm_cost.default_user_limit_usd` is the fallback for accounts without one (null = unlimited). Account limit beats the default.
- Enforced in `LLMRouter` (`UsageGuard.check`, `pai/llm/limits.py`): a call is refused once used >= limit, so chat and agents are covered; voice speech-to-text and text-to-speech cost is NOT attributed to a user or checked (only its LLM calls are). `/chat` checks first and answers with a plain failed message. Slash commands call no model and keep working (`/usage` shows why). Calls with no user (system work) are never limited. Unpriced calls cost nothing, so they cannot be limited.
- Users read their own figures at `GET /account/usage` (profile page); `GET /system/users/usage` lists every account (admin).

## Plugin dependencies

- A plugin declares what it needs in its manifest: `dependencies` (pip) and `postInstall` (commands starting with `python`,
  e.g. `python -m playwright install chromium`). The **device agent** runs them when the plugin is installed
  (`pai_device.plugins.PythonPluginAdapter._install_dependencies`), as the agent's own user, streams the output, stamps
  `.deps-installed` (a failure leaves no stamp, so the next start retries). The key is `postInstall` in the manifest.
- Anything that needs root (apt libraries, e.g. Chromium's) cannot be in `postInstall`: put it in `docker/Dockerfile.device`.
  Keep downloaded browsers inside the device volume (`PLAYWRIGHT_BROWSERS_PATH=/home/pai/.pai/browsers`) next to the stamp,
  or a recreated container keeps the stamp and loses the files.
- Every third-party import in a plugin artifact must be in its manifest `dependencies`.
- A freshly installed plugin version is DISABLED on that device until enabled (`POST /plugins/{id}/enable {device_id}`).

## Testing through the REST API

`docs/api_reference/test.md` is the guide for driving a RUNNING stack over HTTP: login and the `X-PAI-Device-Id` header, channels
(`log.tail`), transfers, plugin install/enable/settings, device switches, chat/tasks, watches and reading traces
(`data/traces/<date>/<request_id>.jsonl`). Rules that apply to every such test:
- Use the user's own account from `PAI_EMAIL` / `PAI_PASSWORD`; never write credentials into files or commits.
- **Never approve a confirmation yourself** (`POST /tasks/{id}/confirm`): approval is the user's decision in the app. An
  approval-gated request waits for the person; do not script around it.
- A path in a request is read on the DEVICE that sends it, not on the machine running `curl`.
- `docker exec -i` is needed to pipe a script into a container.
- A step reported `completed` after a few milliseconds did not run anything: check `executor_id` and the output in the trace.
- Clean up (close channels, cancel transfers, delete watches and test files).

## Adding Things

### New API endpoint
1. Add route function in `src/pai/api/routes/<domain>.py`
2. Use `Depends(get_current_user)` for auth
3. Access `request.app.state.context` (`PAIAppContext`) for managers
4. Return a Pydantic model

### New capability (server-side)
1. Register in `src/pai/orchestration/builtin_capabilities.py` or a plugin manifest
2. Implement handler in `src/pai/orchestration/builtins/`
3. Add to `BuiltinExecutor.execute()` dispatch

### New prompt
1. Create `prompts/<category>/<name>/v1.0.0.j2`
2. Create `prompts/<category>/<name>/_meta.yaml` with `id`, `current`, `variables`, `versions`
3. Access via `prompt_registry.get("<category>.<name>")`
4. Declare all Jinja2 variables in `_meta.yaml` — `GoalDecomposer.initialize()` validates this at startup

### New manager
1. Inherit from `Manager`
2. Override `_on_initialize()` and `_on_shutdown()`
3. Wire into `app_context.py` and add it to the orchestrator's component list (`TaskOrchestrator.initialize` starts them in order)

### New memory type
1. Implement `initialize()`, `shutdown()` lifecycle
2. Add to `MemoryManager.__init__()` and call from `recall_for_prompt()`

---

## Tests

Everything passes in ONE process: `.venv/bin/python -m pytest tests device/tests -q` (about 1660 tests, 2 to 3 minutes; run it with nothing else using the machine, the leak tests measure memory) and, in `frontend/`, `flutter test` (about 1100) and `flutter analyze` (no errors or warnings; about 129 info-level findings, mostly `deprecated_member_use`, as of 2026-12-11). The old stale files were rewritten or deleted.

Things that bit before, so they do not come back:
- Tests that measure memory growth (`tests/leaks`) must not depend on what ran before them. The app used to leave the process-wide stdlib logger at level NOTSET after shutdown (fixed in `shutdown_logging`), which made pytest retain every debug record. Hot-loop tests must wait for the event bus queue (`await bus._event_queue.join()`) each step or they measure a backlog.
- Never `import conftest` / `__import__("conftest")` in a test: with several test directories in one process it returns another directory's module. Expose what you need through a fixture (the consent `kit` has `kit.manifest`).
- A widget test that awaits a stream's `close()` can hang if the screen never subscribed; pump past the screen's bounded waits instead (see `test/ui/screens_golden_test.dart`, "streaming assistant reply"). The HUD backdrop animates forever, so use a few fixed `pump`s, not `pumpAndSettle`.
- Goldens (`test/goldens`) are regenerated on purpose: `flutter test test/ui --update-goldens --plain-name "<name>"`, then look at the images. `test/ui/failures/` holds committed failure images; leave them.
- A test double that `implements PluginManager` (test/ui/fakes.dart) needs every member the screens read (`deviceId`, `hasSettingsKnown`...).

**Parallel runner** (`scripts/run_tests_parallel.py`, standard library only; no pytest-xdist): picks the side(s) from the git diff (`--all`, `--only backend|frontend`, `--list`; the path rules mirror `.github/workflows/tests.yml` and a test keeps them in step; git unreadable = both; directories you touched run first) and starts ONE `flutter test` for the frontend (`FLUTTER_BIN`/`--flutter`/PATH; `PAI_SKIP_GOLDENS=1` unless `--goldens`; `frontend/pubspec.lock` is restored if `pub get` rewrote it; it finishes before `tests/leaks`). For the backend it runs every `tests/<area>` and `device/tests` as its own pytest process (`-j`, default half the cores, at most 8), biggest directories first, `tests/leaks` last and alone because it measures memory. Each directory's output goes to its own log (path printed at the end) and a failing directory shows its `FAILED` lines at once; exit status is 0 only if every directory passed. It sets a throwaway `SECURITY__JWT_SECRET` / `SECURITY__ENCRYPTION_KEY` for the children when your environment has none (a few tests in `tests/security` and `tests/task_events` need one and only passed before because another test file set it first); a real value is never replaced. `pytest-xdist` is installed too (dev dependency): `--xdist N` splits each directory over N workers on top (never `tests/leaks`), and `.venv/bin/python -m pytest <one dir> -n auto -q` works for a single directory. If a directory fails only here, rerun it alone (`.venv/bin/python -m pytest <dir> -q`) before believing it. The one-process command above stays the reference for CI. Tests: `tests/utils/test_run_tests_parallel.py`.

**Plugin registry tests** (`plugin_registry/tests/`, run by `.github/workflows/plugin-manifests.yml` and by `scripts/run_tests_parallel.py`): `.venv/bin/python -m pytest plugin_registry/tests -q`. They are STANDALONE: no `pai` import (a test fails if one appears), only the plugins, `registry_kit.py` and, to run an artifact the way a device does, the separate `pai_device` package. `registry/` checks EVERY manifest (layout, version, id, platform/device types, schemaVersion never decreasing, `changelog.summary`, artifact files, naming); `plugins/<plugin_id>/` loads that plugin's own artifact or manifest and tests only it. Everything that needs the BACKEND is in `tests/plugins/test_registry_*.py`: the packager, the `bump-plugin` / `pai-validate-manifests` tools, the risk table and path parameters (`registry_risk_known_gaps.json`), and `test_registry_vs_backend.py` (the registry's copy of the platform and device-type vocabulary, and the manifest format range). tests.yml runs them when anything under `plugin_registry/plugins/` changes. Never add files inside a released version folder (`pai-check-plugin-versions` fails).

**Standalone packages** (`packages/*`, one test folder each, no `pai` import): `.venv/bin/python -m pytest packages -q` runs all of them in one process, so a test file name must be unique across the packages (`test_<package>_standalone.py`, not `test_standalone.py`). CI runs them as the `packages` part of `tests.yml`.

**Always-runnable subset** (no broken imports, no external services):
```bash
.venv/bin/python -m pytest tests/prompts/ tests/security/ tests/causal/ tests/utils/test_timezone.py tests/tasks/test_task_repository.py -q
```

---

## Security Notes

- `requires_confirmation` on `TaskSpec` is **never read from LLM output** (the decomposer ignores it and leaves it `False`; it is a seed, so a plan view shows `false` even for a capability that will ask). The gate is decided at **run time** from the manifest, the user's grants and taint (`SecurityManager.authorize` -> the `task.confirm` span) — an adversarial LLM cannot skip confirmation gates
- `PromptGuard` sanitizes all memory/history before it enters the planning prompt
- The desktop `shell` plugin (1.0.5+) runs ANY command line the user approved; only an owner who sets `PAI_SHELL_WHITELIST` on the device limits it. It refuses a command longer than the approval shows (4000 characters) or with hidden characters. `shell_server` keeps its whitelist, checked at invoke time on the device. The backend has NO plan-time whitelist check wired today (`GoalDecomposer._check_precondition` is called but is a no-op for real manifests because it reads `command_prefix` while manifests say `commandPrefix`; `PluginGuard.check` is never called and would raise): design_docs ISS-0009, ISS-0029
- `shell.exec` is HIGH risk, not hard-denied: it asks **every time** ("once"), or once per **session** for that exact command. Never "always", never "any command": `consent.binding.BOUND_PARAMETERS` makes the server refuse (`binding_too_broad`) and ignore any grant that doesn't pin `command`, and the dialog hides "Any parameters" (`required_binding_keys`). It can't be scheduled (nobody to approve; `ScheduleValidator.preflight`). Hard denies are now only CRITICAL-risk actions (e.g. `system.execute`); `SystemRestrictionsPolicy.BLOCKED` is an empty set (its old names could never be registered; design_docs ISS-0012). Pinning `command` also pins `cwd` when the call has one (`binding._PINNED_WITH`).
- All authorization decisions are written to the audit log: in memory (recent 10 000) and, batched in the background, the `audit_events` table of the main database, kept `security.audit.retention_days` (90) and pruned daily (`security/audit/db_repository.py`, PAI-SEC-014; a database failure is logged and retried, never blocks a request). Admin panel: Manage > Audit log (`GET /admin/audit`, `/admin/audit/export`)
- **Login tokens are signed with `SECURITY__JWT_SECRET`** (`config.secrets.jwt_secret`). There is no default: `create_app` calls `pai.security.tokens.auth.configure_jwt_secret`, which refuses a missing, placeholder or under-32-character secret (`openssl rand -hex 32`). Outside a server (scripts, unit tests) the same env var is read on first use. `SECURITY__ENCRYPTION_KEY` is required but reserved: nothing encrypts with it yet. Token lifetime is `PAI_JWT_EXPIRES_MINUTES` (default 7 days), not `security.authentication.access_token_expire_minutes` (there is no refresh flow yet, so wiring the 30-minute config value would sign users out every 30 minutes).
- Device-reported permissions are **advisory**: the app reports, per installed plugin, what the user allowed on that device (`POST /plugins/device/{id}/permissions`, owner only, stored in `device_plugins.permissions`). The router stops offering capabilities whose declared permission is `denied`/`pending` there and explains why (`permission_not_allowed_on_device`). The device re-checks its folder settings before every invoke, but NOT the reported permission states (design_docs ISS rows from the device audit); an unreported permission is unknown and blocks nothing. Only Linux reports so far (Android prompts on request, so it has no read-only query; other platforms have no `permissionStatus` yet).
- Keyboard/mouse control (`input` plugin) can only be approved **once per action** by default. `security.authorization.input_grant_scope: session` (config.yaml) additionally offers "approve for this session" (never "always" for high-risk actions). It is enforced server-side from one derived set (`ApprovalPolicy.always_approve_for`, via `always_approve_from_config`); camera control stays once-only either way. A capability that declares the `input` permission always asks, so `input.status`/`input.stop` deliberately declare no permission (ending control must never need a prompt).

- **Remote access is per device and off by default.** Acting on a device from OUTSIDE it (another of the user's devices, the web, a schedule, an agent) needs the owner's switch on THAT device: `allow_remote_install` (install/uninstall/enable/disable plugins) and `allow_remote_invoke` (run plugin capabilities). One rule, `pai.security.remote_access.remote_access_denial`, fail-closed (someone else's/unknown device = "not found"); it runs in `SecurityManager.authorize` (every plugin run: chat, schedules, agents, the tester) and in the `/plugins/*` install/uninstall/enable/disable routes. "From the device itself" = the request's `X-PAI-Device-Id` header (`get_source_device_id`) equals the target; every client must send it. The device re-checks on its own side (the `connected` frame and `device.remote_access` frames carry its switches; it fails closed until told; invoke frames carry `source_device_id`, install commands `requested_by_device`). Owner-only `GET/PUT /devices/{id}/remote-access`, audited. `/plugins/{id}/report-*` and `/plugins/device/{id}/installed` are owner-only too.
- **Remote installs are tracked operations, not polling.** `POST /plugins/{id}/install|uninstall` returns an `operation` (`pai.plugins.operations.PluginOperations`: requested → delivered → downloading → verifying → installing [→ awaiting_permission] → succeeded | failed(code, message, hint)). The target device sends `plugin.progress` WS frames (and the final `report-install`); every change is pushed to the owner's connected devices as `{"type": "plugin.operation", "operation": ...}` and on the event bus; a watchdog fails operations whose device went offline or silent; `GET /plugins/operations[/{id}]` is for first load/reconnect. Raw device text stays in `error_detail`; clients see the stable code + plain message + hint.
- **Device credentials (PAI-managed containers).** A container never gets the owner's password. The owner can also get such a secret for a machine they run themselves (`POST /devices/enrollment-token`, web Settings > Devices "Sign-in code"; the only way in with two-step verification), and a device credential wins over an e-mail/password that are also set. The backend mints a single-use, 15-minute enrollment secret (`pai.devices.enrollment.mint_enrollment`, only its hash is stored in `device_enrollments`); the device sends it as `PAI_ENROLL_TOKEN` to the public `POST /devices/enroll` and gets a **device-scoped JWT** (`typ=device`, `dev=<id>`, 7 days; `pai.security.tokens.device_scope`), saved in `<state_dir>/device_token` and renewed through `POST /devices/token/refresh`. `decode_access_token` returns `None` for it, so every login-only route/WebSocket refuses it; `AuthMiddleware` lets it through only on `device_path_allowed` (register, heartbeat, plugin catalog/artifacts/reports, transfers, its own `/devices/{id}/...`), and `get_source_device_id` returns the token's device instead of trusting the header. Routes with a device id in the body call `enforce_device_scope`. A device token can never confirm tasks, chat, change switches or open terminals. Tests: `tests/security/test_device_enrollment.py`, `device/tests/test_device_credential_signin.py`.
- **Forgotten passwords** (PAI-SEC-013, no e-mail): an admin issues a one-time code (`POST /system/users/{id}/password-reset-code`, Users page lock button; `XXXX-XXXX`, 30 min `security.authentication.password_reset_code_minutes`, a new one replaces the old, only a hash in `users.password_reset_hash`, audited without the code) and the user sets a new password with e-mail + code at the public `POST /auth/reset-password` (every wrong answer 400 `invalid_or_expired_code`; 5 wrong tries per e-mail in 15 min = 429 `too_many_attempts` and the code is voided; success ends older sessions). `pai/security/password_reset.py`; tests `tests/security/test_password_reset_code.py`.
- **Admin plugin policies** (PAI-PLG-017, `pai.plugins.policies`, table `plugin_policies`, admin-only `PUT /system/plugins/{id}/policy`, audited): "Enabled for new users" switches a BUILT-IN plugin on for accounts created afterwards (same transaction; existing accounts untouched); "Ask before each use" makes every action of a plugin ask, once only, whatever else would answer (remembered grants, pre-approvals, agent session grants; schedules refuse it). It only tightens, and an unreadable policy table makes every plugin action ask (fail-closed).
- **Registration** (PAI-SEC-016, `pai/security/registration/`): `allow_registration` false = invite only; true + `registration_approval` = a new account without a code is stored `users.status = pending`, gets 202 and NO token, cannot sign in (403 `account_pending`) and its tokens never count (`login_revocation.make_state_of`) until an admin approves it (admin panel Manage > Registrations, `POST /admin/registrations/{id}/approve`; reject = delete the account). An admin-issued invite code (`XXXX-XXXX-XXXX`, SHA-256 only, optional e-mail, `invite_code_days`) works once in EVERY mode and makes the account active; a bad code is 400 `invalid_invite_code`, never ignored. `POST /auth/register` allows 10 refused or waiting sign-ups per address per hour (an account that works at once is not counted) and 25 waiting accounts (429 `too_many_attempts`). Public `GET /auth/registration` gives the mode. Tests: `tests/security/test_registration_*.py`, `node --test tests/admin/js/registrations_model.test.mjs`.
- **Two-step verification** (PAI-SEC-015, `pai/security/two_factor.py`, `/account/two-factor`): optional per account, TOTP (RFC 6238, ±1 step, a code works once: `two_factor_last_step`) or one of 10 hashed recovery codes; the secret is Fernet-encrypted with a key derived from `SECURITY__ENCRYPTION_KEY`. The setup answer carries `qr_image` (the `otpauth://` link as an SVG QR drawn on the server with `segno`), shown by the web Settings page. Login with it on returns a 5-minute `typ=2fa` challenge (never a token), `POST /auth/login/two-factor` trades it + code for the token; 5 wrong codes per 5 min = 429. `decode_access_token` refuses any token with a `typ`. `security.authentication.require_two_factor_for_admins` (default false) makes admin routes 403 `two_factor_setup_required` until set up; admins reset a user's (audited). `pai-device` password sign-in cannot pass it: use a sign-in code (see Device credentials). Tests: `tests/security/test_two_factor.py`, `flutter test test/ui/two_factor_test.dart`.
- **User Settings page:** `GET /api/v1/account/settings` (alias `/settings`), a static shell; profile/password/devices/plugins/activity come from `/account/*`.

---

## Memory

- Memory (short-term, episodic, vector, long-term, knowledge graph, procedural) is written by `MemoryManager` only, and **every write goes through `MemoryGuard`** (`src/pai/memory/safety/`, see its README). Tool/web/assistant text can never become a preference, procedure or graph fact.
- Reads are per-user: the short-term, episodic, long-term `get_*` and procedural stores raise `ValueError` without a `user_id`, but `MemoryManager.recall` returns empty instead and `VectorStore.search` / `LongTermMemory.retrieve` do not require a user (design_docs ISS-0059); recalled items are re-sanitized and quarantined data is never returned.
- Use typed models (`RecallResult`, `ToolOutcome`, `Provenance`, `ProcedureStep`) — do not pass raw dicts between memory components.
- **Curation** (PAI-MEM-011, `memory/curation.py`, `memory.curation`, on by default, route `llm_routes.memory_extract` = the local model): after each turn (background, inside `store_interaction`) a model returns typed facts (`FactKind`), entities (`EntityType` + `Relation`, for the graph), a one-line gist and `keep`. Code drops anything whose evidence is not quoted from the USER's text or whose value words are not in that quote, and self relations (`works_at`, `lives_in`...) need an "I ..." quote; MemoryGuard still vets every write. Facts upsert by `<kind>.<slot>` key (newer replaces older) and are always recalled (`KNOWN ABOUT THE USER`); vector/episodic keep the gist; any failure = the rule `FactExtractor` + transcript. Tests: `.venv/bin/python -m pytest tests/memory/test_memory_curation.py -q`.
- **Provenance and deletion** (PAI-MEM-012, PAI-API-009): every fact, graph element and workflow keeps the chats it came from (`memory/sources.py`). Deleting a chat (`pai/chat_deletion/`) stops its work, deletes its rows in one transaction (`storage/session_purge.py`) and purges every other place with repeatable steps until all succeed (`deleted_sessions`); a fact another chat also stated stays, with that chat's value. **A new store or table that keeps anything per chat, request or task must be added to `chat_deletion/steps.py` or `session_purge.py`**, and a memory write must carry its `session_id`. Tests: `.venv/bin/python -m pytest tests/server/test_chat_deletion.py tests/memory/test_memory_forget_session.py -q`.
- Tests: `.venv/bin/python -m pytest tests/memory -q`.
- **Plan pitfalls** (`orchestrator.plan_lessons`, default off; `pai/planning/lessons.py`): when a plan needed a correction and the corrected plan then ran successfully, `Planner` leaves `plan.metadata["corrections"]` (codes from the closed `Pitfall` set, mapped from the checker's own messages) and `store_interaction(pitfalls=...)` keeps them on the goal's `Workflow` in procedural memory (validated against the enum: free text is dropped/raises, so nothing a user, tool or model wrote is stored). Recall adds `KNOWN PITFALL: <fixed hint>` lines next to `KNOWN PROCEDURE`. A successful replan (`orchestrator.replan_on_failure`) adds `step_bad_input` / `step_needed_missing` / `step_result_check` for the failure classes it repaired (`lessons.from_failure_classes`; permission, timeout and device failures teach nothing). Tests: `.venv/bin/python -m pytest tests/memory/test_memory_pipeline.py tests/planning/test_plan_coverage.py -q`.

- **Repair lessons** (PAI-MEM-014 R2, `memory/repair_lessons.py`, `memory.learning.repair_lessons`, default off): after step repair or a replan worked, the tool, parameter, failure class and the looks used are kept per user, **never a value**; after two repairs the planner is told (`WHAT FAILED BEFORE`), and the repairer offers those looks first. Three hinted failures in a row, 90 unused days or the last chat's deletion drop a lesson. **Known names** (R4, `memory/known_names.py`, `memory.learning.known_names`, default off): after a repair PAI asks "Remember that X is Y?" and stores it only on the button (`/account/learned/names/{id}`); never for bound, destructive or risky tools; **nothing in a chat, file or tool result may confirm one**. The owner sees and forgets entries (with plan pitfalls) at `/account/learned` and in Settings, web and app (`memory/learned.py`); **anything new PAI learns about a user must appear there**. Tests: `.venv/bin/python -m pytest tests/memory/test_repair_lessons.py tests/server/test_learned_api.py -q`; `node --test tests/admin/js/web_learned.test.mjs`; `flutter test test/learned`.

## Voice & streaming

- Realtime voice lives in `src/pai/voice/` (see its README for the wire protocol and security model); `WS /voice/stream`.
- Replies stream everywhere: the orchestrator pushes sanitized text into a `ReplySink`; `POST /chat/stream` is SSE. Never bypass `StreamingSanitizer` when streaming model output.
- Voice requests carry `Origin.VOICE`; never accept spoken confirmation for a risky action.
- **Kokoro** (`voice.text_to_speech.provider: kokoro`, `voice/providers/kokoro_tts.py`): free natural voice from the self-hosted speech server (`pai-whisper`, the same as Whisper). The server never downloads a model on a request; the settings reload installs it (`voice/whisper_install.py`).
- **Moonshine** (`voice.speech_to_text.provider: moonshine`, `voice/providers/moonshine_stt.py`): free streaming speech-to-text on the CPU, no Hindi or Kannada. Models and voices are pinned with SHA-256 in `config/models/moonshine_catalog.json`; never edit it by hand, run `scripts/generate_moonshine_catalog.py` when the library version changes.
- **Listening on the device** (per device, default server; `frontend/lib/services/voice/device/`, `GET /voice/device-models`): the app recognizes speech itself and sends `input.speech` instead of audio, only when `session.ready` says `device_listening`; any failure returns to the server. Changing the Moonshine version means the Android and Linux build hashes AND the catalogue. Tests: `tests/voice/test_device_listening.py`, `flutter test test/voice/device_listening_test.dart test/ui/speech_place_picker_test.dart`.
- **Speaking on the device** (same place, same picker): the server sends `assistant.speak` pieces instead of audio and counts as spoken only what `output.progress` says was heard; on failure the server speaks the pieces not begun. The server's own voice (`/voice/voices`) is chosen in the app too (`services/voice/server_voices.dart`). Tests: `tests/voice/test_device_speaking.py`, `flutter test test/voice/device_speaking_test.dart`.
- Tests: `.venv/bin/python -m pytest tests/voice tests/chat tests/llm -q`.

## Latency (chat and voice)

- **Fast conversational path** (`pai/orchestration/fast_route.py`, `orchestrator.fast_chat_path`, on by default): before planning, `FastRouter` decides CHAT or ACT. Rules first (small talk with no action wording = CHAT; any action/device/data wording = ACT), then at most one tiny classifier call on the fast `chat_router` route (hard timeout); any doubt or failure = ACT. CHAT skips the planner LLM call (`Planner.chat_only_plan`, the plan the planner would have returned) so the reply streams after ONE fast-model round trip instead of planner (3.5 to 6 s) + reply. The trace has `orchestrator.route` (`route`, `how`) and `orchestrator.planner` (`fast_chat_path`).
- **Plan while classifying** (PAI-ORCH-036, `orchestration.speculative_planning`, on by default): when the rules cannot decide, the classifier and the planner run AT THE SAME TIME; the planner's events are held (`planning/held_events.py`) and published on ACT, dropped on CHAT. Trace: `orchestrator.route` `how=llm_while_planning`, `orchestrator.route_classifier`.
- **Planner defaults** (PAI-LLM-012, `design_docs/10_llm_and_voice/fast_planning_defaults.md`): every planner route on `deepseek/deepseek-v4-flash-0731` with `llm_reasoning: none` on every planning route (a route without an entry keeps the model's own thinking, 9 to 22 s per correction). Prompt v1.3.20 puts everything per-request (time, device, retry) AFTER the capability list so the prefix is cacheable; keep it that way (`tests/prompts/test_goal_decomposition_cache_layout.py`).
- **Timing in the chat progress** (PAI-FE-013): SSE `status`/`step` frames carry `elapsed_ms` (since the request arrived) and `ChatResponse.elapsed_ms` the total; the app (both looks) and the web chat show each line's time and the total.
- **Activity feed** (PAI-FE-014): a finished `step` frame carries `summary` ("12 entries", "wrote 2.1 KB"), built by `planning/step_summary.py` from the output's SHAPE only (numbers and plain field names, never output text); step names are -ing actions (prompt v1.3.21). Web, quiet card and HUD show the steps open while the request runs, with "⎿ <summary>" under each finished one.
- **Voice**: the trace's `voice.stt` span starts when the user began talking; the wait that matters is `finalize_ms` on it and the `voice.latency` span (`stt_finalize_ms`, `first_audio_after_speech_end_ms`). TTS segments are synthesized `voice.tts_prefetch` at a time (default 2) while earlier ones play, playback stays in order. AIRouter TTS cannot stream or return raw PCM (it returns a whole WAV per request): for lower first-audio latency use a local engine (`voice.tts: piper|espeak`) or a provider that streams.

## Files plugin ids

- The Files plugin has one id per kind of device: `files` (Linux desktop, native), `files_android` (phones), `files_server` (server devices, Python, `plugin_registry/plugins/files_server`). Same `files.*` capabilities everywhere. Anything that follows the owner's folder rules (live logs, watches, transfers, failure context, document search) must look the plugin up by those ids (`pai.documents.index.FILES_PLUGIN_IDS`, `pai_device.files_plugin`), never hardcode `files`.
- `files.grep`, `files.grep_groups` and `files.count` are the same on all three (from `files` 1.2.9 on desktop and phone): a change to one goes into all three (Python, `linux/src/files_search.cpp`, `FileSearch.kt`), and `plugin_registry/tests/registry/test_registry_shared_search.py` compares desktop with server.
- `files_server` keeps every path inside the allowed folders (default `/tmp/pai`, `/data/pai`; the owner adds more in the plugin's settings) and out of system and secret folders (`/etc`, `~/.ssh`, ...), whatever the settings say. It also owns the `redactPatterns` setting that live logs and saved failure lines use. Since 1.2.0 it searches files of any size in blocks (40 s, then `complete: false` and `note`); `files.grep` is shared with the desktop plugin, so a new parameter there needs the contract, while `files.grep_groups` and `files.count` are its own. Tests: `.venv/bin/python -m pytest plugin_registry/tests/plugins/files_server device/tests/test_files_plugin_ids.py -q`.

## Agent plugin and computer control

- The agent is a **built-in plugin** (`pai.agent.plugin`, id `agent`): backend-provided, nothing to install, shown in the plugin lists (`builtin: true`), off until the user enables it (`POST /plugins/agent/enable`, Settings page, plugin screens). Its capabilities (`agent.*`) carry `plugin_id="agent"`, `requires_user_enable=True`; `CapabilityRouter._build_index` only offers them to users who enabled it, and `POST /agents` returns 403 `agent_plugin_disabled` otherwise.
- **Computer control**: the capability contract every platform implements is `src/pai/agent/COMPUTER_CONTROL.md` (`computer.observe/click/type/key/scroll/swipe/long_press/apps.*/status`, reusing the existing `screen` / `input` permissions). The agent perceives through `pai.agent.computer.format_observation` (a compact element list, never raw JSON/base64) and follows the COMPUTER CONTROL rules in `prompts/agent/react` v1.2.0.

## Built-in plugins (web_search, maps, notes, documents, agent)

- **Provider contract** (standalone package `pai_providers`, `packages/pai-providers`, PAI-BIP-011; PAI's `.env` key naming in `pai/common/provider.py`): `SearchProvider` and `MapsProvider` are `ServiceProvider`s: `name`, `needs_key`, `kind`/`family`/`env_group`, `check()` (missing key says which `.env` variable), `health()` and `readiness()` (configured or not, `ReadinessState` ready / missing_key / missing_url / invalid_url / unsupported / cooling_down, the `.env` variable NAME; NEVER call the service), `describe_http_error()` / `http_error()`, and one error base `ProviderError(message, failure=ProviderFailure)` (`SearchError`, `MapsError`). Set the failure kind where you raise: `unreachable`, `timeout`, `server_error`, `rate_limited`, `auth`, `not_configured`, `unsupported`, `bad_reply` fail over in auto mode; `bad_request` and an error with NO kind (not found, bad input) never do. Generation, OCR, voice and LLM providers do not use it yet (PAI-BIP-010 phase D).
- **Auto mode** (PAI-BIP-010, `provider_auto_failover.md`): `maps.provider` / `web_search.provider: auto` runs every operation through a `ProviderChain` over `auto_order` (null = free providers only: `[osm]`, `[duckduckgo, searxng]`; a paid provider is used only when the admin lists it) and fails over to the next READY provider on a provider failure; a valid empty answer is returned as is. Per-provider circuit breaker (3 failures in 60 s, or one 429 / key refused, opens it for `auto_cooldown_seconds`, default 120; in memory, reset by a reload), each provider at most once per operation, budget 2 x `timeout_seconds`. Results carry `provider` and, after a failover, `providers_tried`; trace span `provider.chain`. A service operation is ONE closure over one provider (a trip's geocode and route never mix providers); maps place ids are `<provider>:<id>` in auto and `get_place_details` always goes to the issuer (no failover). A named provider behaves exactly as before. Settings warns (saves anyway) when no provider in the auto order is ready.
- **Readiness and probe**: `GET /admin/providers` keeps `providers` (active ones) and adds `families` (every maps / web search provider: readiness, circuit, last failure, last probe; never a key). `POST /admin/providers/{family}/{provider}/probe` (admin only) makes ONE real call (maps geocodes a fixed public place, search a fixed query, limit 1), 1 per provider per minute (429), audited, never automatic, never changes readiness. Admin Settings shows readiness chips and `auto_order` as a ranked list; Resources has a Providers card with the Probe button. Tests never call a provider: use an `httpx.MockTransport` client (`provider._client`). Tests: `.venv/bin/python -m pytest packages/pai-providers/tests tests/common/test_provider_chain.py tests/maps tests/websearch tests/config/test_provider_auto_settings.py tests/server/test_provider_admin_api.py -q`.

- Provided by the backend, registered with `plugin_manager.register_builtin_plugin(...)`, switched per USER (`POST /plugins/{id}/enable`, listed at `GET /account/plugins`), OFF by default; it applies to all the user's devices and the per-device remote switches do not apply (`is_builtin_plugin`; install on a device is refused). Their capabilities carry `plugin_id=<id>`, `requires_user_enable=True`.
- `web_search` (`pai/websearch/`): `web.search*`, `research.search_papers|scholar`, `web.get_page_metadata|resolve_url`. Eight providers behind `web_search.provider` (reloadable; or `auto`): duckduckgo, searxng, brave, tavily, serper, serpapi, exa, firecrawl; keys in `.env` (`WEB_SEARCH__<NAME>_API_KEY`). **Allowances** (PAI-BIP-010 phase E, auto only): `web_search.quotas` (`limit`, `period` day|month|once, `cost_per_call`, `reserve`, `expires`) makes a provider metered: every attempt is counted before the call in a `QuotaLedger` (`pai_providers/quota.py`, `<data_directory>/provider_usage/web_search.json`, kept across reloads), a used-up one is `quota_exhausted` until it renews, and `auto_strategy: weighted` refills the metered providers' places in `auto_order` by a weighted draw (allowance left / time left) while free providers keep theirs. Tests: `.venv/bin/python -m pytest tests/common/test_provider_quota.py tests/websearch -q`. URL readers fetch from the server through `websearch/fetch.py` (SSRF guard: public addresses only, every redirect hop checked) and ask first.
- `maps` (`pai/maps/`): `maps.geocode|reverse_geocode|search_places|search_nearby|get_place_details|get_directions|get_route_options|calculate_eta|calculate_distance|get_static_map`. Two interchangeable providers behind `maps.provider` (reloadable; or `auto`): `osm` (no key: Nominatim + Overpass + OSRM; the public servers are rate limited, point `nominatim_url`/`overpass_url`/`osrm_url` at your own) and `google` (`MAPS__GOOGLE_API_KEY`: Geocoding API, Places API (New), Routes API; never the legacy Places/Directions APIs, which new Cloud projects cannot enable). It never reads a device's GPS: every position is `{lat, lng}` or an address the caller gives (geocoded, first match reported back). Distances/bearings are computed in code (`maps/geo.py`); travel times are typical, no live traffic; `get_static_map` returns an OpenStreetMap link, no image. Place and step text is untrusted map data. Tests: `.venv/bin/python -m pytest tests/maps -q`.
- `notes` (`pai/notes/`): `notes.*`; storage is config (`notes.storage: database|files`), per-user, quota and size limits. The app's Notes screen (its own tab, `frontend/lib/ui/notes/`; while the user's Notes plugin is off it shows a "turned off" page with a switch, and every `/notes` route answers 403 `notes_plugin_disabled`) lists, reads, creates, edits/renames and deletes the user's own notes through `GET/POST /notes`, `GET/PUT/DELETE /notes/{id}` (`api/routes/notes.py`, owner only, someone else's = 404; the same store as the `notes.*` capabilities). Tests: `tests/server/test_notes_api.py`, `flutter test test/notes`.
- `todo` (`pai/todo/`, PAI-BIP-012): `todo.add|list|update|complete|reopen|delete` and `GET/POST /todos`, `PATCH/DELETE /todos/{id}` (403 `todo_plugin_disabled`). Due days are in the user's time zone (`due.py`); a reminder is an ordinary schedule written in the item's own transaction. Only delete asks. Screens: the app's To-do tab (`frontend/lib/ui/todo/`, reloads on `plan.completed`) and the web Settings section (`api/user/todo-settings.js`). Tests: `flutter test test/todo`, `node --test tests/admin/js/todo_settings.test.mjs`, `.venv/bin/python -m pytest tests/todo tests/server/test_todo_api.py -q`.
- `documents` (`pai/documents/`): `document.search` plus the format-agnostic `document.list|create|read|write|summarize`, `document.parse|extract_tables|query_table`, `document.index|unindex|ask`, `document.ocr` and `document.generate_image|audio|video` on the user's UPLOADED files (id or name). One format registry (`documents/formats.py`) knows each type: text of any extension (md/txt/json/yaml/...; JSON validated), csv, xlsx, docx (light Markdown in, python-docx), pdf (read only). Any non-program file can be stored; `BLOCKED_EXTENSIONS` (exe, sh, macro-enabled Office...) never. Unsupported creates (pptx, images, archives) say so plainly; unknown binaries read back as metadata. Totals are computed in code (`documents/tables.py`, `Decimal`, unreadable cells are reported in `skipped`, never guessed); the model only words the result. Spreadsheet text is written as TEXT (csv cells starting `= + - @` are prefixed `'`), a workbook with charts/images/macros is refused for edit, edits are serialized per file, the previous version is kept as `<id>.prev`, and a stale search index is dropped. `GET /documents/uploads/{id}/download` returns the file to its owner. `read` with `structure=true` returns an outline plus sections (`documents/structure.py`); `summarize` sends sections with their headings and, when a document does not fit one call, summarizes it part by part (at most 8) and combines. Indexing happens only when asked (`document.index`, one file or `all`); `document.ask` answers from the indexed excerpts with file/page sources (boundary-wrapped, guarded; anything text-like is indexable through the format registry). `document.ocr` (`documents/ocr.py`, config `ocr:`, restart to change the engine) reads text from images and scanned PDFs: engine `tesseract` (local program run without a shell, one page at a time, time-limited, installed by `docker/Dockerfile.backend`; nothing leaves the server) or `vision` (the vision model; the capability then ASKS FIRST). A PDF page with a text layer is used as is; scan pictures are taken out with pypdf (needs Pillow). `save_as` (.txt/.md/.docx) keeps the text as a document that `document.index` can index. Output is untrusted data. Tests: `.venv/bin/python -m pytest tests/documents/test_ocr.py -q`. `document.generate_*` (`pai/generation/`, config `generation:`, reloadable, LLM keys are reused only for that company's default endpoint) call an OpenAI-compatible images / audio-speech / videos API or Gemini (Imagen / Gemini image, Gemini speech wrapped as WAV, Veo; the provider is chosen PER KIND, keys `GENERATION__API_KEY` and `GENERATION__GEMINI_API_KEY`, the Gemini key goes only to the Gemini host), ASK FIRST every time (outside service, costs money), check the usage limit, record metered cost, verify the result type from its bytes, cap its size and save it as a document (never overwriting). Speech only for audio; video is a polled job bounded by `poll_timeout_seconds`. Tests: `.venv/bin/python -m pytest tests/generation tests/documents -q`.
- Tests: `.venv/bin/python -m pytest tests/websearch tests/notes tests/maps tests/documents tests/orchestration/test_builtin_plugin_gating.py tests/server/test_builtin_plugins_api.py -q`.

## Integrations (outside services over MCP)

- `src/pai/integrations/` (see its README; PAI-PLG-019, `integrations.enabled`, default off, read at startup): one reviewed file per service in `connectors/<id>.yaml` decides which tools exist, what each may do (`effect`) and every text the model sees; the server only gives parameter types. A user's connected tools are per-user capabilities `<connector>.<tool>` (`CapabilityRouter.services`), run by `McpExecutor`. `integrations/wiring.py` is the one place that connects the feature to the rest.
- **Authorized like a plugin, never like a built-in:** `capability_router.needs_authorization(target)` is the one rule for planned steps and `execute_action`, and `TaskManager.gate` the one place that decides whether a task waits for the user. "Enabled" = an active connection with the tool on. `EFFECT_POLICIES` (`capabilities.py`): read = no question, may be scheduled and run per item; write asks; outward / destructive ask every time and are never scheduled. Results are untrusted (taint) and stay out of traces for services with an account.
- A server a user adds by address (`integrations/custom.py`, `integrations.custom_servers: off|admins|users`): its `CustomSpec` is built from the server's own list and stored on the connection; effect `unknown` = HIGH, always asks; tools start off and a changed one goes off again (`look_again`); requests go through `PublicOnlyTransport`. Read a user's services with `services_for(user_id)`, never `connectors`, or one user sees another's.
- A service without a usable MCP server gets one of PAI's own in `integrations/servers/` (YouTube; Outlook, OneDrive and Teams over `graph.py`): they import nothing else from `pai`, run by `LocalServers` in process under a `https://<name>.pai.invalid` address, so everything else treats it like any server.
- A service may ask its own question in the middle of a call (Google's `/v1`): `TaskManager.ask_while_running` shows it as a second approval of the same task; PAI never answers it itself, never picks an "always" choice, and an unattended run is refused (`CallProblem.NEEDS_USER`).
- The approval for a connected service shows `ConfirmationInfo.facts` (account, and what an id stands for: `subject` in the connector file, looked up by the server) and every parameter in full; a tool that can reach other people is `outward`.
- A web search chosen after a connected account was read asks first (`pai/tasks/private_data.py`): its query could carry the data out.
- API: `/api/v1/integrations` (`api/routes/integrations.py`), owner only; a token goes in and never comes out.
- Browser sign-in (`auth: oauth`, `integrations/oauth.py`, `api/routes/integrations_sign_in.py`): needs `integrations.public_base_url`; the MCP library does the protocol, PAI only ties a sign-in to one PAI account and one browser (link -> page naming the account -> cookie). Never take the user from the URL. The only public paths are `/integrations/oauth/start` and `/integrations/oauth/<hash>/callback`.
- Microsoft: `outlook` / `onedrive` (personal) and `outlook_work` / `onedrive_work` are two connectors each over one server, `teams` is for work accounts only, all with one app (`INTEGRATIONS__MICROSOFT__CLIENT_ID` / `..._SECRET`, guide `docs/installation/microsoft-services.md`). A connector file may say `same_as: <id>` and give only what differs; write `{name}` in a tool's text for the service's name. What is odd about a company's sign-in goes in `oauth.COMPANIES`.
- Google (`client: google` in a connector file; Calendar, Gmail, Drive) needs the owner's own app: `INTEGRATIONS__GOOGLE__CLIENT_ID` / `..._SECRET` in `.env`, guide `docs/installation/google-services.md`. Without them the three services are not offered.
- Screens: `frontend/lib/ui/integrations/` (opened from Capabilities) and `api/user/integrations-settings.js` (web Settings). Tests: `flutter test test/integrations`; `node --test tests/admin/js/integrations_settings.test.mjs`.
- Tests: `.venv/bin/python -m pytest tests/integrations -q -n 4` (a real MCP server inside the test; no network).

## Admin Plugin Lab (dev only)

- Admin Plugins tab: click a plugin row for the full manifest as formatted HTML, a manual capability test (form from the schema) and an LLM test (what the planner does with a request for this plugin). `src/pai/api/routes/dev_plugins.py` (`/system/dev/plugins/*`), `static/js/plugin_lab*.js`; design `design_docs/02_plugin_system/admin_plugin_lab.md` (PAI-PLG-014).
- Every route is **404 unless `admin.dev_tools` (or `PAI_ADMIN_DEV_TOOLS=1`) is on AND `app.environment == "development"`** (`AdminService.dev_tools_enabled`), and admin only. Invoke goes through `orchestrator.execute_action` as the admin on the admin's OWN devices (schema-checked first); it never approves a confirmation. The LLM test's "only this plugin" is a real filter: `context["only_capabilities"]` narrows what `GoalDecomposer.decompose` shows AND validates against (chat.* stays). Runs are background + polled (`/invoke/start`, `GET /runs/{id}`, cancel); failed runs link to `/system/traces/{id}/diagnose`; LLM test cases are saved in `<admin.history_dir>/plugin_lab_cases.json`.
- Tests: `.venv/bin/python -m pytest tests/admin/test_dev_plugin_lab.py -q`; `node --test tests/admin/js/plugin_lab_model.test.mjs`; `tests/planning/test_decomposer_only_capabilities.py`.

## Server operations plugins (system_server, git_server, docker_server)

- Python, stdlib-only plugins for SERVER devices (`deviceTypes: [server]`), one artifact file each in `plugin_registry/plugins/<id>/1.0.0/linux/`. `system_server`: `system.info|cpu|memory|disk`, `process.list|kill`, `network.check`, `service.status` (reads `/proc`, no shell). `git_server`: read-only `git.status|log|diff|show|branch`, hardened against repository config (`core.fsmonitor`, hooks, external diff off, refs after `--`); its folders are `PAI_GIT_ROOTS` (device `ROOTS_ENV`). `docker_server`: `docker.ps|logs|inspect|stats` and `docker.start|stop|restart` (docker CLI, validated names, env NAMES only, secrets blanked).
- Permissions: `server.read` (low) for looking, `process.control` (high) for `process.kill` and docker start/stop/restart; both are pinned to one pid / container (`consent.binding.BOUND_PARAMETERS`), so they ask every time and cannot be scheduled. A resource a manifest uses must resolve to a registered declaration (`tests/security/test_manifest_permissions_resolve.py`); `system` cannot be used (it is `system.execute`, CRITICAL, hard-denied).
- `shell_server` (same `shell.exec` as the desktop Shell plugin, server devices): the command is split with `shlex` and executed WITHOUT a shell; same prefix whitelist (read-only default; `PAI_SHELL_WHITELIST` replaces it), `find -exec/-delete` and `git --output` refused, `cwd` only inside `PAI_SHELL_CWD_ROOTS` (default home), time limit, output cut, secrets blanked. Still `shell.exec`: HIGH risk, asks every time, pinned to the exact command, not schedulable.
- `files.list` (`files_server`) returns `entries` as a LIST of names (`details` keeps the tab text). One `/entries/N` of it is a file handle on the device that listed it (`planning/artifacts.py` `LIST_PRODUCERS`, `listing_entry_handle`), accepted only by file parameters (`files.read|stat|grep|hash`, ...); the listing itself or any other text is still refused for a path.
- Tests: `.venv/bin/python -m pytest plugin_registry/tests/plugins/system_server plugin_registry/tests/plugins/git_server plugin_registry/tests/plugins/docker_server plugin_registry/tests/registry/test_registry_server_ops_shared.py plugin_registry/tests/plugins/shell_server -q`.

## Causal analysis (why did a request fail?)

- `src/pai/causal/` (see its README; offline, read-only) wires the standalone engine `packages/pai-causal` (`pai_causal`: graph, builder with a pluggable span schema, analyzer with a pluggable rule list; PAI-OBS-012) with PAI's span names (`PAI_SCHEMA`) and rules (`PAI_RULES`). It builds a graph from a stored trace, finds the root cause with deterministic rules (no model), replays the router's recorded decisions with counterfactual probes, and proposes fixes as TEXT for the user. Nothing in it executes a capability or changes a switch; replay is admin only; `/why` explains only the caller's own requests.
- **Traces Overview** (admin Traces, default tab; PAI-OBS-009): one page per request built client-side by `static/js/trace_overview_model.js` (pure, node-tested) from the stored spans: tool calls (input/output/status), model calls, memory reads/writes, tasks per stage/replan, what the planner was shown, route and strategy; rows open their span. Linked traces (an agent's tool calls, an agent run the request started, the run a call belongs to) come from `GET /system/traces/{id}/chain` (`pai.observability.chain`, admin only, bounded). Values are shown as stored (already masked); never re-read. The **Latency** section (`trace_latency_model.js`) cuts the wait into before planning / planning / execution, each opening its steps; a new span worth showing needs a label in its `STEPS`. `capability_selector.select` carries `steps` (what RAG, keywords and the model each kept and left out; `tool_selection_model.js`) and every `llm.response` its `reasoning_ms` / `reasoning_tokens` (`_estimated` when the server sent no count).
- **Script tab** (admin Traces, PAI-OBS-014, `static/js/trace_script_model.js` pure, `views/trace_script.js`): the script of a request with the lines that run now lit, a card with the values of each call, and a replay. The scheduler writes the lines and the place of every call on `dag.execute` (`script`, `planning/script/trace_view.py`) and, before a step starts, where its values come from on `script.prepare:*`; the values themselves only with `tracing.tool_results: full` (`views.passed_values_view`). Tests: `.venv/bin/python -m pytest tests/planning/script/test_script_trace_view.py -q`; `node --test tests/admin/js/trace_script_model.test.mjs`.
- **Model call timing** (`pai/llm/timing.py`): `llm.response` carries `ttft_ms`, `first_text_ms` (after thinking), `avg_token_ms`, `tokens_per_second` (whole call). `openrouter` / `airouter` / `local` read every answer as a stream to measure it; the caller still gets a whole one. Tests: `.venv/bin/python -m pytest tests/llm/test_call_timing.py -q`.
- Surfaces: admin `GET /system/traces/{id}/graph|diagnose|replay` and `/system/traces/proposals`, the `/why` slash command (`request.diagnose`), the admin Traces "Why did this fail?" button. Tests: `.venv/bin/python -m pytest tests/causal packages/pai-causal/tests -q`.

- **Tool results in the reply prompt** (`orchestration.tool_summary_block_max_size`, default 4000) are fitted by `orchestration/result_block.fit_json`: compact JSON, long text fields shortened step by step so EVERY list item keeps a place; trailing items are dropped (and counted) only when short fields still do not fit. Never cut the JSON string (a plain `[:N]` once left the reply seeing 1 of 5 papers). Tests: `tests/orchestration/test_result_block.py`.

## Live planner tests (a real model)

- `tests/planning/live/` builds the real planner stack (prompt, decomposer, verifier, manifests) and calls a real model. They are deselected by default (`-m 'not live_llm'`); run them on purpose: `PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY="$(grep '^LLM_API_KEY=' .env | cut -d= -f2-)" .venv/bin/python -m pytest tests/planning/live -m live_llm -q -o addopts=""`. The key is read from the environment only. `PAI_LIVE_PROMPT_VERSION=v1.3.6` plans with an older prompt to compare. `PAI_LIVE_LLM_PROVIDER=airouter` plans through the hosted gateway instead (model `alibaba/qwen3.7-flash`, reasoning `low`; `PAI_LIVE_LLM_MODEL` / `PAI_LIVE_LLM_REASONING` override). It costs money, so ask the user first; the key is `LLM_PROVIDERS__AIROUTER__TEST_API_KEY` (from the environment) and no other: `tests/planning/live/llm_key.py` refuses the server's `LLM_PROVIDERS__AIROUTER__API_KEY` and a different `PAI_LIVE_LLM_API_KEY` (ISS-0510). A new script that calls a real model takes its key from `live_llm_key`. A real model is stochastic: one failure is a sample, not a verdict; rerun and compare versions before changing a prompt. State of play: `design_docs/ISSUES.md` ISS-0247 / ISS-0248.
- **Generalisation** (tiers runner, `plan_tiers_live.md` 5e): about 30% of the tier scenarios are HELD OUT (`tests/planning/live/tiers/split.py`, frozen; a new scenario needs an entry). Fix the planner with `--split dev` only and never read held-out failing plans (hidden unless `--show-heldout-plans`); keep a change only if held-out does not drop. `--paraphrases 3` plans committed rewordings (`tiers/paraphrases.json`, made once by `scripts/generate_tier_paraphrases.py`) and reports original vs paraphrased.

## Capability retrieval (what the planner is shown)

- `orchestration.capability_retrieval` (default off) shows the planner only the capabilities that fit the goal; `capability_retrieval_mode` picks who chooses, in order (`planning/capability_retrieval.py`, `STEPS`; the first confident one decides): `keywords` (default; `capability_select.py`, no model), `llm` (then keywords), `hybrid` (keywords, then llm), `rag` (`capability_index.py`: closest families by meaning, the memory embedding model), `rag_keywords`, `rag_llm_keywords` (rag narrows, the others choose from what is left), `tools` (`tool_pick.py`: single tools by words and meaning together, plus their `COMPANIONS` and the siblings their text names; connected services only when the request points at them; words alone while the index is not ready; the shortest list and the fewest misses, no model). `capability_keyword_ranking: weighted|bm25` applies wherever keywords do. The `llm` step (`llm_capability_select.py`, route `planner_capability_select`; the deprecated `capability_selector_route` still names another route) picks FAMILIES from a one-line-per-family list, then, in ONE more call, the tools of all chosen families with more than 6 capabilities. Compare the modes with `scripts/compare_capability_retrieval.py [--llm --sample 40]` (`--llm` calls a real model; read its warning about the keyword numbers). Always offered: only `chat.` + the last plan's capabilities (and `plan.continue` while a stage is left); the scheduler, task list and shell have to match, so a new tool people ask for in other words needs an entry in `SYNONYMS` (family or full id). The index is built at startup and kept across a settings reload (`TaskOrchestrator._warm_tool_index`).
- **Short prompt** (PAI-ORCH-034 7.8, ISS-0513): `goal_decomposition` v1.4.1 has eleven short sections; its rules stay within 1000 tokens for a normal request (`tests/prompts/test_goal_decomposition_sections.py`), a workflow renders only with a tool of its family, and rules + tools are the system message. `orchestration.compact_tool_text` (default off, reloadable, `planning/tool_text.py`) shows tools in a short form; the checker keeps the full schemas and a refused plan is corrected with the full text. Token budgets per part: `data_dependent_plans.md` 7.8.
- **Plan repairs in code** (PAI-ORCH-034 7.9, ISS-0515): `planning/plan_links.py` makes a step wait for the step that makes its file, and the last reply for every step; `schedule_checks.with_repeat` fills `repeat` from the time given; a reference inside a text is refused; `tool_pick` offers `text.format` with every request that has several parts, and `data.select` when it chooses among items. Prefer such a check to another prompt rule. Tests: `tests/planning/test_plan_links.py`, `tests/planning/test_plan_repairs.py`.
- **Tool search** (PAI-ORCH-041, `planning/tool_search.py`, `orchestration.tool_search_on_refusal` / `tool_search_by_planner`, both OFF: no measured gain, design 12.2): searches only the tools that were not shown, among those the plan is checked against. An "I can't" gets one correction with what was found (JSON and scripts); a JSON plan may answer `{"find_tools": "..."}` (`goal_decomposition` v1.3.30; scripts have `get()`). Tests: `tests/planning/test_tool_search.py`.
- The planner prompt (`goal_decomposition` v1.3.16+, PAI-ORCH-034 phase 4; v1.3.18 rewrote the always-shown core one rule per sentence, design 7.6) renders a family's rules (files, transfer, notes, maps, agent, `data.select` ...) only when that family is shown (`families` = id prefixes of the shown capabilities, `capability_families`); safety rules are never gated. So a family missed by retrieval also loses its rules: give a built-in family `keywords=` (maps has them since v1.3.16). Tests: `tests/prompts/test_goal_decomposition_shrink.py`.
- In `llm` mode a model that gives no usable choice (an error, an unparsable or empty answer, or longer than `capability_selector_timeout_seconds`, 4 s for the WHOLE choice) hands over to the keywords (`fallback_from` on `capability_selector.select`, `retrieval_fallback_from` on the planner span); when only its second round fails, the families it chose are shown whole. When neither can tell, the FULL list is shown, and a plan naming an unshown capability is re-planned with everything. The trace's `retrieval` attribute on `decomposer.decompose` says what happened (`llm:<families>`, `llm_failed`, ...). The same span records the effect: `retrieval_by` (keywords|llm|rag|none), `retrieval_tokens_full|shown|saved`, `retrieval_saved_pct` (estimated, capability block only) and `retrieval_select_ms`; a retry or the full re-plan shows `retrieval: retry|full_replan` with 0 saved. `retrieval_shown_ids` / `retrieval_hidden_families` list exactly what the planner was offered (admin Traces: Highlights on the planner span). Spans: `capability_selector.select` (mode, by, reason, keyword result) with the model calls under it, `capability_selector.families` and `capability_selector.tools:<families>` (answer, chosen); present whenever retrieval is on, the model ones only in modes with `llm`. The model selector's own small calls are not in `saved`: compare `retrieval_select_ms` and the `llm:` spans. Tests: `.venv/bin/python -m pytest tests/planning/test_llm_capability_select.py tests/planning/test_capability_select.py tests/planning/test_capability_retrieval.py tests/planning/test_tool_pick.py -q`.

## Task references (plan output -> later task)

- Behind `orchestration.task_references` (default ON since 2027-01-02; a script's own reference to a file PAI made works without it). A plan parameter may be `{"$ref": {"task": "<id>", "path": "/pointer"}}`; `DAGScheduler` replaces it with the earlier task's output just before `TaskManager.run`, so authorization, the confirmation dialog and the audit log see the real value. Design and limits: `design_docs/01_orchestration/dag_planner/task_references_design.md` (section 18); code: `pai/planning/references.py`.
- Inline values only (text/json/number/boolean/list, 64 KiB; texts for files and summaries 256 KiB); never into `shell.`/`input.`/`keyboard.`/`computer.`/`transfer.`/`agent.`/`chat.`/`schedule.`/`watch.` capabilities, `BOUND_PARAMETERS` capabilities or device-choosing parameters (`ref_denied`, enforced in the planner, verifier and scheduler). Output descriptors (`pai.tasks.values.describe_output`) go to traces, never the value.
- **Taint** (`pai/planning/taint.py`, `orchestration.task_reference_taint`, default on): a value read through a `$ref` from a task whose output is untrusted (everything not on the trusted allow-list: web, files, clipboard, model text) marks the consumer (`metadata.tainted_inputs`). Such a task cannot use a remembered grant or a pre-approval: it asks again, once-only (`ConfirmationInfo.untrusted_inputs`, scopes `[once]`). Tests: `.venv/bin/python -m pytest tests/planning/test_task_taint.py -q`.
- **List into text**: a list result never fills a text parameter (nothing converts it silently). The planner adds the builtin `text.render_list` (`pai/dataops/`, no model, LOW risk, no confirmation; `items` = the list, `template` / `field`, `max_items` / `max_chars` capped) and references its `/text`. Truncation is reported (`dropped`, `truncated`), a template can only name plain item fields, every value is one line, and the result is untrusted (a note made from it asks once-only). Prompt `goal_decomposition` v1.3.12. Tests: `.venv/bin/python -m pytest tests/dataops -q`.
- **Pick and combine** (PAI-ORCH-034 phase 1, `pai/dataops/`, family `data_ops`, no model, LOW risk, no confirmation): `data.select` picks items out of a list result (`items` = a `$ref`; `where` at most 4 ANDed clauses of `field` + a fixed `op` + a literal, `sort_by`/`order`/`first` 1..50; numbers and ISO times compare by type, an uncomparable value is left out and counted in `skipped`; result `{items, count, matched, first, skipped}`); `text.format` fills a `{name}` template with values given as top-level parameters named after the placeholders (a `values` object is flattened; literal or `$ref`, at least one `$ref`, objects refused, lists rendered like `text.render_list`, per-value/total caps reported in `truncated`). Plan-time checks in `planning/data_ops.py`: field names against the producer's declared items (refused with the real names), placeholders vs values. A `data.select` over a `files.list` keeps the file-handle rule: its `/first/name` (or `/items/N/name`, `/items/*/name` for `files.read_many`) is a file on the listing device for a FILE parameter only, and the scheduler checks the name is one the listing returned (`artifacts.selected_entry_handle`). Taint is a pass-through (`taint.PASS_THROUGH_OUTPUT_IDS`, `output_tainted`). Structured items: `docker.ps` `containers` (docker_server 1.0.2), `files.list` `items` (files_server 1.1.9, native files 1.2.6 Linux; not Android yet). Prompt `goal_decomposition` v1.3.15. Text a plan saves as the user's data (`files.write`, `artifact.create`, `notes.create|update` body, `document.create|write` content: `goal_decomposer.CONTENT_PARAMETERS`) must be a `$ref`, quoted from the goal/conversation, or asked to be composed; text an earlier step should produce is re-planned once, then asked about, and a `$ref` written as a quoted string is refused (ISS-0337). Tests: `.venv/bin/python -m pytest tests/dataops tests/planning/test_saved_text_grounding.py -q`.
- **Once per item** (`foreach` phase A, PAI-ORCH-006 / PAI-ORCH-034 phase 2, behind `orchestration.task_foreach`, default off, needs `task_references`; `pai/planning/foreach.py`): a step with `"foreach": {"task": "<list step>", "path": "/items"}` runs once per item, taking it as `{"$item": "/name"}`; a later step reads every result with `{"$ref": {"task": ..., "path": ..., "aggregate": "collect"}}` (input order, a failed item stays as `{"_error": <class>}`). Each `$item` becomes a `$ref` at the item's own pointer, so file handles, types, taint and `ref_denied` hold per item. Only read-only steps that never ask (`stage_first.PROBE_CAPABILITY_IDS`, below HIGH, not bound, no manifest confirmation); an item that would still ask fails closed in `TaskManager._confirm_gate` (`foreach_needs_confirmation`), never one dialog per item. Caps are security settings: `security.authorization.foreach_max_items` (20, a longer list fails, never cut), `foreach_max_concurrency` (4), `foreach_max_per_plan` (2). Prompt rule in v1.3.17, shown only while the switch is on. Tests: `.venv/bin/python -m pytest tests/planning/test_foreach.py tests/prompts/test_goal_decomposition_foreach.py -q`.
- **Output shapes** (`pai/planning/output_shapes.py`): a capability may declare its result in the manifest (`outputSchema`, mirrored in `manifest.schema.json`) or on a built-in (`output=`). The planner sees it as a `result:` line and a `$ref` path/type is checked against it while planning. Undeclared = not checked. Tests: `.venv/bin/python -m pytest tests/planning/test_output_shapes.py -q`.
- **Vision** (`src/pai/vision/`, see its README): `image.describe` (builtin, asks first) sends a photo/screenshot from an earlier task to the `vision` LLM route (`llm_routes.vision`; a model with `vision` in models.yaml). `LLMMessage.images` carries pictures (user messages only); traces never contain the pixels. Tests: `.venv/bin/python -m pytest tests/vision -q`.
- **Server-produced files**: `artifact.create` (builtin) makes a text file held in the `ArtifactStore`; a later device task takes it as a file reference and `FileStager` copies it server -> device through `transfer.send` (`from_device: "server"`, asks first).  `transfer.send` itself may take it as `path` (the whole result, the one reference it accepts; `to_device` stays written): the scheduler sets `from_device: "server"` and marks `path` tainted, so it asks every time, once only. Section 26 of the design doc; tests: `.venv/bin/python -m pytest tests/transfer/test_server_produced_files.py -q`.
- Tests: `.venv/bin/python -m pytest tests/planning/test_task_references.py tests/prompts/test_goal_decomposition_task_references.py -q`.

## Invented capability ids

- The planning model sometimes writes an id that does not exist (`maps.find`) on long plans. The rejection feeds back the nearest real ids (`planning/did_you_mean.py`: same family first, word overlap with a few synonyms, at most 3) so the retry converges; an id is NEVER rewritten automatically, an unverified guess must not run. Behind `orchestrator.constrain_capability_ids` (default off) the planner request also carries a JSON schema (`planning/plan_schema.py`) that limits `capability` to the ids it was shown (`LLMRequest.json_schema`; `LLMRouter` sends it as `response_format` only to the `local` provider, vLLM, and retries once without it if the server answers HTTP 400, remembering that for the process). Design `design_docs/01_orchestration/dag_planner/invented_capability_ids.md`; tests `.venv/bin/python -m pytest tests/planning/test_invented_capability_ids.py tests/llm/test_schema_constraint.py -q`.

## Script plans (in progress)

- The model writes a short Python script and PAI compiles it to the task DAG (PAI-ORCH-042 to 046). Built so far: P1 (PAI-ORCH-043), `src/pai/planning/script/`, used by nothing yet: `parse_script` checks a script, `arguments_of` / `printed` replay it with the results known so far. PAI's own interpreter walks the syntax tree: **never `exec`, `eval` or a subprocess**, one handler per node and no default, a missing value is never guessed, limits are checked before a large value is made (`security.script.*`, `ScriptLimits`). A new function or method goes into `library.py` with its size check and a line in `test_script_same_as_python.py`.
- P2 (PAI-ORCH-044 section 4), used by the live tests only: `ScriptAuthor.write` (`script/author.py`, prompt `planning.script`, route `planner_script`, at most 2 corrections). Names come from `script/catalogue.py`; a well-known tool (`ls`, `docker.ps`, `notify`) is a row of `script/shell_names.py`, compared with the newest manifest by `test_script_catalogue.py`, and **every new capability family needs a line in `FAMILIES` there**. Rules on how tools are used: `script/tool_checks.py` (facts from `script/reader.py`; nothing is refused for something unknown). Live: `PAI_LIVE_PLAN_LANGUAGE=script` with `scripts/run_live_planner_tiers.py --split dev`.
- Tests: `.venv/bin/python -m pytest tests/planning/script -q -n 8` (random scripts are compared with real Python; `random_scripts.py` makes them).

## Staged planning (plan, run, plan the rest)

- **Planning strategies** (PAI-ORCH-031, `pai/planning/strategies/`): `orchestration.planning_strategy` (`auto` default since 2027-01-02, `single_shot`, `staged`, `hierarchical`) is the switch, reloadable from Settings (group `planning`: a new `StrategyRegistry` is swapped in; a running request keeps its strategy). The old `staged_planning` switch is gone: a saved `true` is read as `staged` (`convert_staged_switch`). A new orchestration setting also needs a group in `config/models/orchestration_layout.py` (Settings page sub-groups and "shown only while" conditions). `auto` (`strategies/auto.py`, words of the goal, no model call) picks `staged` when a later step depends on what an earlier one finds, else `single_shot`; the orchestrator settles it once the goal to plan is known (`request_strategy.settle_strategy`) and pins the pick for the request. Change its wording rule from dev goals only (`tiers/split.py`). A per-request override (`context["planning_strategy"]`) is honoured only with `admin.dev_tools` + development environment + an admin caller. Traces: span `orchestrator.strategy`, `strategy` on the planner span. Tests: `tests/planning/test_planning_strategies.py`, `tests/planning/test_auto_strategy.py`.
- With `orchestration.planning_strategy: staged` (or `auto` picking it; `staged_planning_max_stages` 2): when a later step depends on what an earlier one finds ("open the 3 largest logs"), the planner ends the plan with the builtin `plan.continue` (a marker, LOW risk, offered only while the flag is on and a stage is left; prompt `goal_decomposition` since v1.3.5, current v1.3.16) instead of guessing. After that stage ran, `TaskOrchestrator._run_next_stage` plans again; the second planner call sees the first stage's outputs as a bounded (6000 chars), boundary-escaped DATA block (`stage_results`, via `PromptGuard.inspect_request`), never as instructions. Stage 2 may `$ref` a stage-1 output by its label `s<stage>_<id>` (`pai/planning/stage_refs.py`, `execute(context_outputs=)`, tainted like any ref; never in `depends_on`); steps may carry a `milestone` label. Code: `pai/planning/staging.py`; the plan has no automatic `chat.reply` while it ends with the marker; `plan.completed` is published only after the last stage; the reply is composed from ALL stages' results (`_execute_plan(carried=...)`).
- **Taint**: stage-two values arrive through model text, which `$ref` taint cannot follow, so when any first-stage output is untrusted (`taint.output_untrusted`) EVERY non-chat task of the next stage is marked tainted (`tainted_inputs: ["stage_results"]`): no remembered grant or pre-approval, once-only approval each. If stage two cannot be planned the user still gets a reply written from stage one.
- **Stage before asking** (PAI-ORCH-034 phase 3, `pai/planning/stage_first.py`): while `plan.continue` is offered, a plan that would become a question only because a value comes from a result (a file a listing would choose, after its one hint; text an earlier step should produce, after its one correction: `StageFirstSuggested`) gets ONE more planner call for a read-only first stage. The probe may hold only `PROBE_CAPABILITY_IDS` (below HIGH risk, no declared confirmation); anything else, or a failed attempt, asks the original question. Destructive targets, missing device kinds and user choices are still asked. A plan ending with `plan.continue` is exempt from coverage gaps (ISS-0338).
- Tests: `.venv/bin/python -m pytest tests/planning/test_staged_planning.py -q`.

## Script plans

- `orchestration.plan_language` (`script` default since 2027-01-02, `json` goes back without a restart; reload group `planning`; PAI-ORCH-042 to 046): the planner model writes short Python (route `planner_script`), which PAI parses, checks and interprets itself (`planning/script/`, never `exec`), and compiles to the same tasks. Authorization, confirmation and audit are unchanged. A tool in a loop is one step with a call per round (`c2#0`, `c2#1`; limits `security.authorization.script_max_loops|script_max_calls`). Anything scripts cannot do yet (loops that need the round before, schedules, skills) is planned as JSON. With `replan_on_failure` on, a script whose own call failed is written again as a whole (`orchestration/script_continuation.py`); where the strategy allows another stage a script may end with `more("...")`: the model reads the results (`script/history.py`) and writes the whole script again with the rest (also when a script that should change something chose nothing); `script/calls.py` (`CallLog`) gives back the results of calls already made, so a completed change is never made twice. `after` = wait for it whatever its outcome, `depends_on` = it must have worked; a step the script does not come to is `not_needed`. `this_device` in a script, and "this phone" in the goal, is the device the request came from (`script/this_device.py`, 045 section 6): replaced by its real name before every check; PAI asks (`chat.ask`, `metadata.asked`) when it is unknown, the words do not fit it or it lacks the tool, and never moves the step itself. Tests: `.venv/bin/python -m pytest tests/planning/script tests/orchestration/test_script_requests.py tests/orchestration/test_script_goes_on.py tests/orchestration/test_script_more.py -q -n 6`.
- **Loops that change something** (`orchestration.script_changing_loops`, default ON since 2027-01-02, PAI-ORCH-045 4.3): rounds run one after another (and ask one after another, unless groups are on), at most `security.authorization.foreach_max_items`. PAI makes all calls of a step before the next step, Python takes turns: `script/loops.py` refuses (= JSON) what would differ by its text, `ScriptRunner._check_turns` what the values show (`order_matters`), and a delete does not run for a round whose copy failed (`ScriptCall.beside`). A resumed plan joins rounds that ran, found by content (`TaskManager._owned_by_earlier_run`). Tests: `.venv/bin/python -m pytest tests/planning/script/test_script_changing_loops.py tests/consent/test_changing_loops.py -q -n 8`.
- **One question for several steps** (same switch `script_group_approvals`, scripts and JSON plans, PAI-ORCH-045 4.2): `tasks/approval_groups.py` puts the waiting steps of a plan in one `ApprovalGroup` when nothing else runs (event `approval.group`, `GET /approvals`, `POST /approvals/{id}` `{approve, decline}`, once only, rechecked by hash). It is a view: every step still waits in `TaskManager._confirm_gate`, and `tasks/answers.py` is the ONE place that confirms or denies, for both routes. A changing step asks early and acts in order (`StepTurn.after`, `groups.go_on`); waiting steps hold no place. Never grouped: `asks_alone` (commands, input, screen, `process.kill`), admin "ask each use", reading places. Tests: `.venv/bin/python -m pytest tests/consent/test_approval_groups.py tests/planning/script/test_script_asking_order.py -q -n 8`. Screens: one question at a time (`OpenQuestions` in `frontend/lib/tasks/open_questions.dart`, `questions` in `api/user/approval-dialog.js`, same rule), `approval_group_prompt.dart` (HUD dialog, quiet card) and `PAIDialogs.several`; "Allow" is off for the first 600 ms. Tests: `flutter test test/permissions`, `node --test tests/admin/js/approval_dialog.test.mjs`.
- **Names from a result in bound actions** (scripts only, PAI-ORCH-045 4.5): `script/bound.py` is the ONE list of `BOUND_PARAMETERS` a script may work out (`transfer.send` `path`, `docker.start|stop|restart` `container`); `refused_in_script` replaces `ref_denied` in compile, verifier and runner. `ScriptRunner._check_bound` wants the exact path of a listing / made file on the sending device, or an exact `docker.ps` name of that device; `Ready.asks_again` keeps it once-only even with taint off. Tests: `.venv/bin/python -m pytest tests/planning/script/test_script_bound_values.py tests/consent/test_script_bound_values_ask.py -q`.
- **One question for reading** (`orchestration.script_group_approvals`, default ON since 2027-01-02, PAI-ORCH-045 4.1): `script/places.py` works out from the tasks what a script reads (folder of a listing, a file, `docker.logs` on a device), `tasks/reading.py` keeps the answer while that script runs, `TaskManager._confirm_gate` uses it last, after every refusal and policy. Only capabilities with `effect_of` = READS, below HIGH, not bound; an untrusted value other than a path still asks by itself. `ConfirmationInfo.places` / `GrantRequest.places`; a screen that does not show the places must not send them. A new reading tool that asks needs words in `places._WORDS`. Tests: `.venv/bin/python -m pytest tests/consent/test_reading_question.py tests/planning/script/test_script_places.py -q`; `flutter test test/permissions/reading_question_test.dart`.
- **Scripts on a schedule** (`orchestration.script_schedules`, default on, PAI-ORCH-045 5.6): a function under `@at` / `@every` with one fixed call is an ordinary schedule; anything more is stored as a `ScheduledScript` (`script/scheduled.py`, action `script.run`) and run by `scheduler/scripts.py` without a model. Only the compiler makes one: it travels in the metadata of the `schedule.create` task, the parameters hold its hash, the API refuses it. `script/unattended.py` decides what may come from a result (text to save or tell, a listed file that is only read) and keeps the data of one device off another. Every call is checked when it is made and before each run; a step that would still ask fails (`NEVER_ASKS_KEY`). The clock has no value until a run (`ScriptClock.later()`). Screens (5.7): the API gives `ShownScript` (steps with device, `open`, `uses`; the text) as the parameters; the app shows it with `ui/schedules/scheduled_script_view.dart` in both looks, compares versions in `schedules/script_versions.dart` and groups a history by run (`schedule_run` in the task metadata, `schedules/schedule_runs.dart`). Tests: `flutter test test/schedules`; `.venv/bin/python -m pytest tests/scheduler/test_scheduled_scripts.py tests/planning/script/test_script_unattended.py tests/consent/test_scheduled_script_gate.py -q`.
- **Comparing the languages** (PAI-ORCH-046, 4.3): `scripts/compare_plan_languages.py --runs 5 --split dev --details` (`PAI_LIVE_LLM_URL`, `PAI_LIVE_LLM_API_KEY`) sends goals through the real planner, scheduler and reply in both languages over a simulated home and judges the END STATE (`tests/planning/live/execution/`: `world.py`, `goals.py`, `runner.py`, `report.py`). Every goal needs a right answer in `answers.py` (a test runs them). Change PAI from dev goals only; held-out goals show numbers only. `orchestration.plan_language_fallback` (default on): off = a goal no script can be written for is told to the user (`planning/errors.py` `CannotPlanError`), never planned as JSON. Tests: `.venv/bin/python -m pytest tests/planning/test_plan_language_comparison.py tests/orchestration/test_script_requests.py -q`.

## Data of any size

- `design_docs/01_orchestration/large_data.md` (PAI-ORCH-047; steps 1 to 3 built): three limits for three reasons. On a device only time counts; between steps a value has 64 KiB, a text for a file or a model 256 KiB (`planning/large_values.py`; `tasks/kept_values.py` keeps it in the `ArtifactStore`, the task row holds its beginning, and it is put back for the call or the step fails); a model reads what fits its window AND what it gets through in `llm_context.text_seconds` (15, reloadable; `llm/text_budget.py`, `LLMRouter.text_limit`, learned from its latest long prompts). A longer text is summarized in up to 8 parts (`summarize_long_text`). Nothing is cut in silence: `text.summarize` puts `note` below a summary of a part, counted by code. A script's file for which the goal names no folder and no device goes to PAI's Documents (`planning/script/file_places.py` turns `server.open(...)` into `document.open(...)` before the checks; the reply says where it is; `DocumentOrigin` marks what PAI made). Prefer such a change in code to a correction: a script has only two.
- In a script `cat` / `open(...).read()` ask for the first `READ_AT_MOST` bytes (`script/shell_names.py`); a hint about a size there must match the real plugin (`test_script_large_files.py` runs it, also over 1 GB). The errors of a log are searched, never read with `cat` (`tool_checks._check_errors_of_a_log`): with `grep_groups` (`files.grep_groups`, servers only: each kind of line once, counted on the device), else `grep`. `ResultView.total_at` is a number over everything that newer plugins give.
- Tests: `.venv/bin/python -m pytest tests/planning/script/test_script_large_files.py tests/llm/test_text_budget.py -q -n 6`.

## Replanning after a failure

- Behind `orchestration.replan_on_failure` (default on, `replan_max_attempts` 1, both reloadable): when steps failed ONLY because of their own call (`invalid_input`, `missing_dependency`, `verification_failed`, `plan_error`: `pai.tasks.failure`), `RecoveryFlow.replan` (Phase 1b, before the reply is composed) asks the planner to replace just the failed part, keeping the steps that worked. **Any other failed step (a permission denial above all, a timeout, a transient error, an unclassified one) means no replan at all**: a denial is never worked around. The planner sees outputs and failures as the staged-planning DATA block (`stage_results`, prompt v1.3.8 `recovery`); replacement steps are renamed `r<N>_...`, ALL tainted (each asks again, once-only), run under stage `100*N + stage`, and a replacement that repeats a failed call exactly is refused. Code: `pai/planning/recovery.py`; design `design_docs/01_orchestration/dag_planner/replan_on_failure.md`. Tests: `.venv/bin/python -m pytest tests/planning/test_recovery.py tests/orchestration/test_replan.py tests/prompts/test_goal_decomposition_recovery.py -q`.

## Exploring after a failed reading step

- `orchestration.explore_on_failure` (default ON, PAI-ORCH-038, group `planning`): when only READING steps failed because of their own call, `ExploreRepair` (`orchestration/explore_repair.py`) runs before `RecoveryFlow`: `ExploreFlow` lets the `planner_explore` route pick read-only looks step by step (`planning/explore.py`: `may_look` = `stage_first.only_reads` and below HIGH, checked at offer and at each call; prompt `planning/explore`), then the reply is written from the findings, the user is asked, or `RecoveryFlow.replan(explored=True)` plans the rest. Each look is a one-step plan through `DAGScheduler`, always tainted. A denial ends it; never for schedules, agents, skills. A request that works makes no extra model call.
- One approval per folder: only a folder the user wrote in their OWN message (`folders_named`, code), read-only looks below it, that device, that request. `private_data.EXPLORED_KEY` makes a web search ask once file contents were read. In the prompt's look format `args` stays LAST (the model loses a bracket otherwise).
- Tests: `.venv/bin/python -m pytest tests/orchestration/test_explore.py tests/consent/test_explore_folder_approval.py -q`; real model: `tests/planning/live/test_explore_live.py`.

## Step repair (a wrong value, corrected while the plan runs)

- `orchestration.step_repair` (default OFF, PAI-ORCH-039, group `planning`): when a step fails on a wrong value of its own call, `StepRepairer` (`orchestration/step_repair.py`) looks it up with read-only tools (`orchestration/looks.py`, shared with exploring; route `planner_step_repair`, prompt `planning/step_repair`) and runs the SAME capability on the same device again, before `DAGScheduler` skips the dependent steps. Which steps: `planning/step_repair.py` `repair_refusal`, by code; never anything `security/risk/effects.py` rates hard to undo, bound or destructive parameters, loop rounds, calls inside `try`, schedules, agents or skills; a denial or a timeout is final. Every corrected call is tainted; the reply is told what was replaced. Tests: `.venv/bin/python -m pytest tests/orchestration/test_step_repair.py tests/planning/test_step_repair_rules.py -q`.

## Goal checks (outcome check, "try again")

- **Outcome check** (PAI-ORCH-035 phase A, `pai/orchestration/outcome_check.py`, `orchestration.outcome_check`, default ON): after the LAST stage and before the reply, each tool step (an implicit requirement until the phase C checklist exists) is judged in code from its declared contract (`outputSchema` / built-in `output=`, a manifest `sideEffects`): failed / denied / skipped / `ok: false` / a zero effect (`bytes_written: 0`, `created: false`) = `not_done`, an empty declared list or text = `done_empty`, a declared effect = `done`, anything else `unchecked`. `chat.reply` v1.8.0 gets the `not_done` / `done_empty` lines as a GOAL CHECK block (empty otherwise: the prompt is then byte-identical to v1.7.0) and the planner's pre-written answer is not used when there are any (v1.9.0 also `ONLY A PART: 20 of 134`; v1.10.0, with "the first 250 KB of 12.4 MB" for a file read in part). `goal_met: true|false|unknown` goes on the result and `plan.completed`; verdicts in `plan.metadata["outcome"]`, the plan record's outcome (with `failure_classes`) and the `orchestrator.outcome_check` span. It never re-runs, re-plans or approves anything; a `not_done` is only reported (owner decision). Tests: `.venv/bin/python -m pytest tests/orchestration/test_outcome_check.py -q`.
- **A list says whether it is everything** (PAI-ORCH-047 step 4, `pai/common/extent.py`): a tool that returns a list or text returns and declares `truncated`, and `total` when it can count (`**COUNTED` / `**MAY_BE_PART` in `output=`, `counted()` / `full_page()` first in the result); `part_of()` reads it for the reply (outcome check) and for scripts (`script/parts.py`: a count of a part is never the reply). In a script such a list without a `limit` is given the largest one (`ResultView.all_at_once`), and `script/natural.py` rewrites `notes = notes.list()` / `for note in notes:` before the checks: a habit of Python with one meaning is changed there, never sent back. Connected services: `integrations/pages.py`. `test_builtin_extent.py` / `test_registry_extent.py` fail for a new tool that does not say it. Tests: `.venv/bin/python -m pytest tests/common/test_extent.py tests/orchestration/test_builtin_extent.py tests/integrations/test_service_pages.py tests/planning/script/test_script_parts.py -q`.
- **"Try again"** (phase B, `pai/orchestration/retry_request.py`, `orchestration.retry_without_replan`, default OFF; `retry_window_minutes` 60): a message that is ONLY a retry phrase ("try again", "retry", "again please"; "try again with X" is a new request) refers to the newest acting request of the same user and chat session if it failed or did not meet its goal inside the window. From the stored failure classes: device / network / service failures (or a timeout of a step safe to repeat) RERUN the same single-stage plan through the resume machinery (version N+1 `kind: retry`, completed steps' outputs reused and never re-sent, owned steps joined, the new message's fresh request id, `pre_approved=False`: every step that runs asks like a new request); a plan failure, an unknown class or a `not_done` plans AGAIN with a code-built note; a PERMISSION denial or an unsafe timeout is only EXPLAINED and rerun after an explicit "yes" (never worked around). Trace `orchestrator.retry`. Tests: `.venv/bin/python -m pytest tests/orchestration/test_retry_request.py -q`.

## Chat attachments (files with a message)

- `POST /chat` and `/chat/stream` take `attachments: [doc_id]` (at most 5): ids of the user's OWN uploads (`POST /documents/uploads`; someone else's or unknown = 404 and nothing is stored). `pai/documents/attachments.py` reads their text (12k chars per file, 30k total, text/docx/pdf as the uploads allow) and the orchestrator hands it to the REPLY step only, as an `ATTACHED FILES` data block (`chat.reply` v1.6.0 introduced it; current is v1.10.0) after `PromptGuard.inspect_request(attachments_block=...)` escaped boundary tokens. Its TEXT never reaches the planner, so a file cannot choose a capability; the planner sees only the names and ids (`planning/attachment_names.py`, `goal_decomposition` v1.3.22 ATTACHED FILES block, names cleaned and boundary-escaped) so it neither asks "which document?" nor lists uploads for an attached file. The message stores only `{id, name, truncated}` (`ChatMessageOut.attachments`), never the text. Images are not supported yet (they need the vision path). Tests: `.venv/bin/python -m pytest tests/documents/test_chat_attachments.py tests/prompts -q`.

## Agents

- Long-running, spawnable, talk-to-able ReAct agents live in `src/pai/agent/` (see its README); the system starts them via the `agent.start` builtin capability or `POST /agents`, and users converse over `WS /agents/{id}/ws` or `POST /agents/{id}/messages`.
- An agent's tools are the user's own capabilities, run **only** through `orchestrator.execute_action` (authorization, confirmation, audit unchanged). Give every call a unique request id (the orchestrator de-duplicates identical actions per request id). Agents can never be granted `agent.*`/`chat.*`.
- Tool output is untrusted DATA: sanitised by `PromptGuard`, size-bounded, boundary-wrapped. Never put it in the instruction part of a prompt. Never send empty text to `sanitize_response` (it returns a canned reply).
- Prompt: `prompts/agent/react` (versioned like any other; see Prompt Versioning).
- Tests: `.venv/bin/python -m pytest tests/agent tests/prompts/test_agent_react_prompt.py -q`.

## Skills (step-by-step processes)

- `src/pai/skills/` (see its README; PAI-ORCH-023, `skills.enabled`, default off, reloadable): a user's named procedure, run by `/run <name> [value ...]` or `POST /skills/{id}/run`. `SkillRun` is the `hierarchical` engine with the user's steps as the outline, pinned for the request (`SkillStrategy`, `own_outline`) whatever `planning_strategy` says. A step is words (`say`, one planner call) or a fixed call (`do` + `with`, no model); `{{ }}` takes parameters and dates only. Built-in skills are files in `skills/<slug>/`.
- **No authority**: every action still goes through authorization, confirmation and audit; no model adds, drops or rewords a step; only the signed-in owner stores a skill ("make me a skill that ..." / `POST /skills/draft` only writes a draft, `skills/draft.py`, route `skill_draft`; the user saves it; "save this as a skill" = `/skill from-last`, `skills/from_plan.py`, by code: values a later stage chose from results become parameters, never copied). A phrase (`triggers`) starts a skill only as the whole message and never as the answer to a question (`skills/phrases.py`). A denial stops the run. Steps that read a result (`$ref`) need `orchestration.task_references`.
- **Checkpoints** (`checkpoint: <question>` on a step; `skills/pause.py`, `skills/entry.py`): the run ENDS its request as `waiting`; `/skill continue|redo <what>|stop` (or exactly "continue", "change it: ...", "stop" in that chat) is a new ordinary request that goes on from the plan records. Nothing waits in memory, no approval is carried over, a wait ends after `skills.checkpoint_timeout_hours` (24).
- **Guides** (`kind: guide`, `skills/guides.py`): advice without steps. Those that fit a request by its words (no model; at most `skills.max_offered`) go into the planner and agent prompts as a GUIDES block after the capability list; none = the prompt is unchanged. `POST /skills/dry-run` says what fits. A built-in skill is changed through a copy (`POST /skills/{id}/copy`, `forked_from`) and switched off per user (`skills_off`).
- **On a schedule** (`skills/scheduled.py`): a process is the schedulable action `skill.<id>`, only when every step is a fixed call without checkpoint or `$ref` that passes `ScheduleValidator.preflight`; the scheduler runs the steps as separate tasks (no model), and the standing approval covers the stored `_steps`. The user is told how it ended (feed kind `schedule`, fixed text, not repeated within 30 minutes). Tests: `tests/scheduler/test_skill_schedules.py`.
- **Counts** come from `skill_runs` (no stats table): `mostly_fails` for the owner, `GET /admin/skills` (Manage > Skills; people's own skills as totals only). Web: Settings > Skills (`api/user/skills-settings.js`; *Run* hands the message to the chat through `sessionStorage`, never the URL) and the chat's checklist (`api/user/skill-run.js`). Tests: `tests/admin/test_admin_skills.py`, `node --test tests/admin/js/web_skills.test.mjs`.
- The chat stream carries `skill.run` / `skill.step` / `skill.waiting` (the live checklist: `frontend/lib/ui/skills/`, the app's Skills tab). Tests: `.venv/bin/python -m pytest tests/skills -q -n 4`; `flutter test test/skills`.

## Situation (what is going on right now)

- `src/pai/situation/` (see its README; PAI-MEM-013, `situation.enabled`, default off, reloadable): `SituationService.snapshot` reads devices, waiting approvals, running work, watches, agents, transfers, schedules, to-dos and recent failures from the services that own them; the built-in `situation.get` returns it. Nothing is stored. A line holds only names, fixed words, numbers and times: never a log line, goal, parameter, output or error text. Its result is untrusted. A new kind of running work adds a source there. With `situation.in_planner` (default off; plans measured 85/85 with `scripts/run_situation_scenarios.py`, a whole-message "stop it" / "how is it going?" / "is anything wrong?" is answered by code, `situation/direct.py`, design 7.3) both planners get a RUNNING NOW block when the goal asks about now or a picked tool has a part (`situation/block.py`, `select.py`); an agent run gets it once at its start.
- Tests: `.venv/bin/python -m pytest tests/situation -q`.

## Watchers (long-running jobs)

- "Tell me when my training finishes or fails" is `watch.create` (builtin, `src/pai/watch/`, see its README): the DEVICE (`pai-device`, `device/src/pai_device/watch/`) checks a process and/or a log tail locally and sends `watch.report` events; the server (`WatchService`) keeps the latest sample (`watch.status` answers "how is it going?"), and pushes finished / failed / stuck / lost notifications. No LLM runs while nothing happens.
- Failure context (opt-in per watch, owner's switch in the app, NOT a `watch.create` parameter): the device saves the redacted last lines of the log when the job fails; the server keeps them `watch.failure_context_retention_hours` (48) and serves them only at `GET /watches/{id}/failure-context`, never in a view, summary, notification or capability result.
- Safety: remote creation needs the device's remote-use switch; the device re-validates specs and applies the Files folder rules; `watch.*` is never an agent tool. Tests: `.venv/bin/python -m pytest tests/watch device/tests/test_watch.py -q`.

## Live terminal (remote shell on a device)

- Open a shell on one of your devices from the app (Agents screen -> Terminal) or the admin panel (Devices -> Open terminal, its own tab at `/admin/static/terminal.html`). `src/pai/terminal/` (see its README), `device/src/pai_device/terminal.py`, `frontend/lib/terminal/`.
- Transport is WebSocket, never SSH: the device already holds an outbound WS to the backend; the viewer opens a second WS (`WS /terminal/{id}/stream`, single-use 60 s ticket, the login token never goes in a URL) and the backend only relays frames. Nothing typed or printed is stored or logged. It works only while the device is connected.
- Gates, all required: the owner's per-device switch `allow_terminal` (off by default, `PUT /devices/{id}/terminal-access`, audited, pushed in `device_switches`; the device re-checks it on every open and every input batch and kills its shells when it goes off), the caller OWNS the device (admins included: someone else's device = "not found"), the account password re-entered for every session (5 wrong tries per 5 minutes locks it), device connected.
- Not a capability: chat, schedules and agents cannot reach it. Sessions end when the viewer leaves, the device disconnects, the switch goes off, 15 min without input, or 8 h. The shell runs on a real pty as the user running `pai-device` (not sandboxed on purpose); the device kills and reaps the whole process group.
- The terminal page is the ONE admin page with `style-src 'unsafe-inline'` (xterm.js injects `<style>` at run time); scripts stay `'self'`. xterm.js is vendored in `src/pai/api/admin/static/vendor/` (no CDN).
- Tests: `.venv/bin/python -m pytest tests/server/test_terminal_api.py device/tests/test_terminal.py -q`; `node --test tests/admin/js/terminal_client.test.mjs`; `flutter test test/terminal`.

## Admin AI (ask about errors)

- The admin panel's floating **Ask AI** chat bot (a round button bottom-right on every tab; `js/ai_widget.js`, it follows the open request, plus "Ask AI" buttons on Traces and Graph) is a READ-ONLY troubleshooting assistant: `src/pai/admin_ai/` (see its README), `POST /system/ai/ask` (admin only, SSE). It reads traces, plans, causal graphs, diagnoses and device state through six read-only tools, reads PAI's own source (`search_code`, `read_source`, allow-listed folders, no secrets) and explains; it **suggests code fixes as diffs in text** for the admin to review and apply, and cannot change, run or approve anything, and a test fails if a tool name looks like an action.
- Tool output is untrusted DATA (guarded, boundary-wrapped, bounded). The model is `llm_routes.admin_ai` (a provider + model like every route): trace contents go to that model, so point it at your own if they must stay local. Prompt: `prompts/admin/assistant`.
- Tests: `.venv/bin/python -m pytest tests/admin/test_admin_ai.py tests/prompts/test_admin_assistant_prompt.py -q`; `node --test tests/admin/js/ai_chat.test.mjs`.

## Admin alerts

- `src/pai/alerts/` (PAI-OBS-010, `design_docs/07_observability/admin_alerts.md`): `AlertService` checks eight FIXED rules every `alerts.check_interval_seconds` (no model): device offline, provider circuit open, request failure rate (from `dag.completed`/`dag.failed`), user near usage limit, database unreachable/slow, device disk/memory, cloud server hours, and a model route whose last N calls all failed (`llm_route_failing`, from `LLMRouter.route_health`, `pai/llm/route_health.py`; a retired model or refused key). Each rule has `enabled`, `threshold`, `severity`, `notify` (config group `alerts`, reloadable); a rule whose signal cannot be read changes nothing. One open alert per rule + subject (firing -> acknowledged -> resolved; auto-resolved when the cause goes away), kept in the `alerts` table (`retention_days`, `max_alerts`), published as `alert.changed` (admin SSE `alert.*`) and, with `notify`, written to every admin's notification feed (`kind=alert`). Admin-only routes `/admin/alerts` (list, acknowledge, resolve, rules, `PUT /rules/{rule}` saved to overrides.yaml like Settings, `POST /check`); view Manage > Alerts. Tests: `.venv/bin/python -m pytest tests/alerts tests/admin/test_admin_alerts.py -q`; `node --test tests/admin/js/alerts_model.test.mjs`.

## Suggestions (PAI brings something up)

- `src/pai/suggestions/` (see its README; PAI-AGT-008, `suggestions.enabled`, default off, reloadable): a watch that failed or is stuck, a disk nearly full, stopped work on a device that is back. Code picks fixed words; no model reads the event and no log, error or result text is ever in a title or offer. Levels per user and kind (`off`, `tell`, `suggest`); only the user raises one, through `/suggestions` routes. **No capability may be named `suggestion.*` or `rule.*`.**
- An offer is taken by sending `suggestion_id` with a chat message: the server runs its own stored text, once, and **every acting step asks** (`TaskManager.run` marks it tainted). Screens: `api/user/suggestions.js` (web chat and Settings), `frontend/lib/ui/suggestions/` (app: cards above the chat box, Settings section).
- Tests: `.venv/bin/python -m pytest tests/server/test_suggestions.py tests/server/test_web_suggestions.py tests/consent/test_builtin_confirmation.py -q`; `node --test tests/admin/js/web_suggestions.test.mjs`; `flutter test test/suggestions`.

## Code review (overnight model review of a codebase)

- The engine is the standalone package `packages/pai-code-review` (import `pai_code_review`, see its README; design `design_docs/07_observability/code_review.md`, PAI-OBS-008, and `pai_code_review_package.md`, PAI-OBS-013): discover files, split into chunks (ast for Python), review each chunk with the model, drop findings whose quoted code is not in the file, check each survivor against its whole function and other uses, write `report.md|json` and `issues.md`. Resumable (chunk id = path + lines + code hash), bounded, circuit-breaks a dead model. Standard library only and imports nothing from `pai`, so the same code reviews any repo; `src/pai/code_review/service.py` (router-backed model, usage attribution, one run at a time) and `api/routes/dev_code_review.py` are the only PAI wiring.
- **Dev tools only**: every `/system/dev/code-review/*` route is 404 unless `admin.dev_tools` (or `PAI_ADMIN_DEV_TOOLS=1`) AND `app.environment == "development"`, and admin only (same gate as the Plugin Lab). Admin panel: Develop, Code Review. Roots: the repo PAI runs from plus `PAI_CODE_REVIEW_ROOTS`. The model is `llm_routes.admin_code_review`; calls count as the starting admin's usage. Never edits the reviewed code.
- Terminal: `pai-code-review run|resume|report` (model from `REVIEW_LLM_URL`, `REVIEW_LLM_MODEL`, `REVIEW_LLM_API_KEY`; the console script is declared by the package and installed with PAI). Tests: `.venv/bin/python -m pytest packages/pai-code-review/tests tests/code_review -q`; `node --test tests/admin/js/code_review_model.test.mjs`.

## Backups

- `src/pai/backups/` (PAI-API-008, see its README; guide `docs/installation/backups.md`): one `.tar.gz` in `<storage.data_directory>/backups` (0600 files, 0700 folder) with `manifest.json` (schema, row counts, sha256 of every member), every main-DB table as JSONL through SQLAlchemy (PostgreSQL or SQLite, no `pg_dump`), `long_term.db` / `episodic.db` via the SQLite backup API, `config/overrides.yaml` and, with `backups.include_files`, uploaded documents and file notes. Never `.env` or secret-looking files. Config `backups:` (enabled, daily|weekly at HH:MM UTC, `keep_last`, reloadable); admin page Manage -> Backups and `/api/v1/admin/backups` (admin only; back up now, download and delete by id only, audited).
- **Restore is never over HTTP**: `pai-restore-backup <file> [--force]` (`python -m pai.backups.restore`) with the backend STOPPED (it refuses while the server's marker is fresh), verifies every checksum first, restores all tables in one transaction into an empty database (`--force` deletes first, same transaction), then puts files back keeping the old ones as `*.pre-restore-<time>`. Tests: `.venv/bin/python -m pytest tests/backups tests/admin/test_backups_api.py -q`; `node --test tests/admin/js/backups_model.test.mjs`.

## Crash reports

- `pai-device` saves a redacted traceback (`pai_device/crash.py`: home paths, tokens, passwords, e-mails out; 5 kept; 0600) when the agent dies and uploads it after the next start to `POST /devices/{id}/crash-report`, a path a device credential may call for ITS OWN id only. The server redacts and bounds again (`pai/devices/crash_reports.py`: 24 000 characters, 20 per device, 30 days, files under `data/crash_reports/`, no table). The owner reads them at `GET /devices/{id}/crash-reports` (someone else's device = "not found"; a device credential cannot read or clear them). Tests: `.venv/bin/python -m pytest tests/devices/test_crash_reports.py device/tests/test_device_crash_reports.py -q`.

## Managed cloud server

- One PAI-run container per user running `pai-device` (`src/pai/managed_servers/`, see its README): `ManagedServerService`
  (create/start/stop/destroy, idle auto-stop, reconcile), a `ServerProvider` seam with a Docker implementation, config group
  `managed_servers` (off by default). One per user (UNIQUE `managed_servers.user_id`). The container only gets a single-use
  enrollment token (see "Device credentials"), never a password. A stopped server keeps its volume. Device switches stay on the
  device record. Routes: `/servers/*` (`pai.api.routes.servers`). **Only `pai-provisioner` (`docker/Dockerfile.provisioner`, compose profile
  `cloud-servers`) holds the Docker socket**: the backend (`provider: remote`) asks it over HTTP + `PAI_PROVISIONER_TOKEN` and it enforces image, limits,
  names and env itself, so a compromised backend cannot request a privileged container. Deleting the server's device deletes the server. UI: Profile -> Devices in the app (`frontend/lib/cloud_server/`, `ui/profile/cloud_server_section.dart`, `flutter test test/cloud_server test/ui/cloud_server_section_test.dart`) and the web Settings page (`#cloud-server` in `api/user/settings.html`); both create with a size preset, idle timeout and the four switches, and change switches later through the device routes.
  Hardening: `require_sandbox_runtime` (the provider verifies the runtime is really installed before a start), `default_monthly_hours_limit` + per-account admin override (stops a running server at the limit, 403 `compute_quota_exceeded` on start), admin stop/limit routes, and `docker/managed-servers-egress.sh` (host firewall: internet + backend port only).
  Tests: `.venv/bin/python -m pytest tests/managed_servers -q`.

## File transfer between devices

- `transfer.send` (builtin, `src/pai/transfer/`, see its README) relays one file source device -> server -> destination device in resumable, checksummed chunks; the user is asked first (a built-in opts in with `requires_confirmation`; remembered approvals must pin `path` + `to_device`). Each `pai-device` enforces its own folder rules; received files never overwrite or become executable. Every transfer carries percent / speed / ETA / elapsed and is pushed live as `transfer.progress` frames. Tests: `.venv/bin/python -m pytest tests/transfer tests/consent/test_builtin_confirmation.py device/tests/test_transfer.py -q`.

## Versioning (runtime, manifest schema, app, plugins)

- Single source of truth: `[tool.pai.versions]` and `[tool.pai.plugins]` in `pyproject.toml`. Edit there, then `pai-sync-versions --write` (updates `pai/version.py`, `[project].version`, the `schemaVersion` range in `manifest.schema.json`, `frontend/pubspec.yaml`, `frontend/lib/core/app_version.dart`). Never edit those copies by hand.
- A released plugin version (one that exists on `origin/main`) is **immutable**: any change to its folder is a new version (`python scripts/bump_plugin.py <id> patch`; the script is currently broken for the real registry layout, design_docs ISS-0033), which needs `changelog.summary`. Checked by `pai-check-plugin-versions`.
- `src/pai/plugins/manifest.schema.json` mirrors the Pydantic models in `manifest_models.py`; change both together (`tests/plugins/test_manifest_schema.py` fails on drift). Validate with `pai-validate-manifests plugin_registry/plugins`.
- CI: `.github/workflows/{plugin-manifests,versions,release-plugin,tests}.yml`. The tooling modules import without the heavy runtime (`pai/__init__` loads the orchestrator lazily): keep `pai.plugins.{versioning,release,manifest_install}` free of heavy imports.
- Tests: `.venv/bin/python -m pytest tests/plugins/test_version_policy.py tests/plugins/test_manifest_schema.py -q`.

## Prompt Versioning

When editing a prompt template:
1. Create a new version file: `prompts/.../vX.Y.Z.j2`
2. Add the version entry to `_meta.yaml` under `versions:`
3. Update `current:` in `_meta.yaml` to the new version
4. Update any test assertions in `tests/prompts/` that check for specific strings

The registry warns (but does not fail) if the file on disk changes without a version bump. In production (`frozen=True`) the cache is locked at startup.

## Design documentation

`design_docs/` is the engineering design record (module READMEs, feature designs, ADRs, status, `ISSUES.md`). Before changing a module read `design_docs/INDEX.md`, `design_docs/COVERAGE.md` (which doc covers which package) and that module's README; after changing it update the feature's status, `PROJECT_STATUS.md`, `INDEX.md` and `ISSUES.md`, then run `python3 design_docs/validate.py`. **Every feature or bugfix request ends with the design record updated, in the same branch/PR as the code:**
- **Feature:** write its design doc (module folder under `design_docs/`, next free `PAI-<AREA>-NNN` id, same section layout as a neighbouring doc) and add it to the module `README.md`, `INDEX.md` and `COVERAGE.md`.
- **Bugfix:** add the fix details (cause, change, test that proves it) to the design doc of the module it touches (its "Known Limitations" / change history) and to `ISSUES.md`.
- Then run `python3 design_docs/validate.py`. Do not report the work as done before this is finished.

Operational guides stay in `docs/`. Where this file and the code disagree, the audited documents record the code's behaviour.

## Commit messages

Conventional Commits, enforced by `scripts/check_commit_msg.py` (types, scopes and length limit live in that file):

```
<type>(<scope>): <imperative description, lower case, no period, <=100 chars>

<optional body: what and why>
```

- Types: feat, fix, docs, refactor, perf, test, build, ci, chore, revert, style. Scope is optional but must be one of the listed ones.
- Local (fast feedback, bypassable): `git config core.hooksPath .githooks && git config commit.template .gitmessage`.
- Real enforcement is server-side: `.github/workflows/commit-messages.yml` (`commits` and `pr-title` jobs) are required status checks; merge is squash-only with the PR title as the commit message.
- Commits to make here must follow it, ending with the attribution trailer after the body.

## Built-in plugin declarations (backend capabilities)

- A family the user must switch on (agent, web_search, notes, maps, documents) declares `info=<plugin_info factory>` on its `BuiltinPlugin`: `register_user_switches(plugin_manager)` lists it, and `install` stamps `plugin_id` + `requires_user_enable` on every capability (do not set them in the builder). `tests/orchestration/test_builtin_quality.py` holds the standard every built-in capability meets (description, object schema, `output=`, confirmation reason); Every built-in declares `output=`; the handler's real result is validated against it in the family's tests (`jsonschema`), so a shape is a checked promise, not a guess.

- A built-in tool that asks a model about UNTRUSTED data (page, file, picture) calls `pai.llm.guarded_call.ask_about_untrusted` (fenced and cut data, boundary markers escaped, answer through the response guard, empty answer never sent to the guard). `text.summarize`, `document.summarize`/`ask` and `image.describe` use it; do not hand-build the request.
- A family of backend capabilities is ONE `BuiltinPlugin` (`pai/orchestration/builtin_plugins.py`): `id` (prefix of every id it owns; `prefixes` for a family that owns several), `requires` (names in the deps mapping; missing = skipped with a log line) and `build(deps)`. `BuiltinPluginSet.install(deps, registry)` is the one place that registers them and it refuses an id that does not start with the plugin's prefix. Declare a new family as `PLUGIN = BuiltinPlugin(...)` in `pai/<family>/plugin.py` (the ONE module that declares it; its handlers and schemas in `handlers.py`, state/providers in `service.py`, plus a `README.md`: PAI-BIP-009 layout, checked by `tests/orchestration/test_builtin_layout.py`) and add it to `builtin_plugin_list.py`; `tests/orchestration/test_builtin_plugins.py` holds the snapshot of what the migrated families register. Every family is listed in `pai/orchestration/builtin_plugin_list.py` (`ALL_BUILTIN_PLUGINS`) and registered by one `install` call in `app_context.py`. Three groups (PAI-BIP-009): core families (`chat`/assist, `task`, `schedule`, `device`) stay in `pai/orchestration/builtins/`; the pure-code tools (`data.select`, `text.format`, `text.render_list`) are one package, `pai/dataops/`; every service family (maps, notes, documents, web_search, watch, transfer + artifact, vision, agent, text) is its own package with `plugin.py` + `handlers.py` (`agent/plugin.py` holds both its switch info and its `PLUGIN`). The admin test capabilities stay in `pai/api/admin/test_capabilities.py` (there is no `pai/admin` package). `pai/voice` has no capabilities (it is the realtime audio path, not a tool). A family declares `summaries=` ({id prefix: one line on what the whole family is for}; the model that picks families reads it, `tests/planning/test_llm_capability_select.py` requires it). A family also declares `trusted_output=` (ids / `prefix.` whose result is the user's own data: the taint allow-list, `planning/taint.py` keeps only DEVICE plugin ids) and `keywords=` (words for capability retrieval); both are read through `pai/orchestration/builtin_metadata.py` and registered when the `BuiltinPlugin` is created, so a test that needs them imports `pai.orchestration.builtin_plugin_list`.
- **One contract format** (PAI-BIP-009): `builtin_manifest(plugin, capabilities)` (`pai/orchestration/builtin_plugins.py`) describes a family in the device-plugin manifest model (`PluginManifest`; a run-time view, nothing written to `plugin_registry`), with every capability's risk READ from `security/risk/registry.py` (`classify_risk`), never declared by the family; `BuiltinManifestError` when a schema does not fit the format. `tests/orchestration/test_builtin_contract.py` runs the registry's contract checks over built-ins (description of at least 60 characters, every parameter described, `output=` declared, an explicit risk entry, a schema the manifest format can express, shared contracts) against a shrink-only `builtin_contract_known_gaps.json`; it lives under `tests/` because `plugin_registry/tests` must not import `pai`.
- Safety facts about built-ins (risk level, bound parameters, no-reference families) stay in the security/planning packages on purpose: a missing import must never downgrade a risk. `tests/security/test_builtin_safety_consistency.py` keeps them consistent with the built-ins: every built-in that asks first has an explicit entry in `security/risk/registry.py`, and its bound parameters are real parameters.
- **What a capability does** (reads, changes, hard to undo) is one table, `security/risk/effects.py`, for plugins and built-ins: every new capability needs an entry (`tests/security/test_capability_effects.py` fails without one; unknown = hard to undo). `safe_to_repeat` is asked before PAI runs a step again by itself (retry after an unknown outcome, automatic resume, "try again").

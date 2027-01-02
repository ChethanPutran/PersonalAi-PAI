# Personal AI System (PAI)

[![tests](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/tests.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/tests.yml)
[![versions](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/versions.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/versions.yml)
[![plugin-manifests](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/plugin-manifests.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/plugin-manifests.yml)
[![update-tests](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/update-tests.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/update-tests.yml)
[![update-manifest](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/update-manifest.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/update-manifest.yml)
[![release-components](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/release-components.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/release-components.yml)
[![release-plugin](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/release-plugin.yml/badge.svg)](https://github.com/ChethanPutran/PersonalAi-PAI/actions/workflows/release-plugin.yml)

**PAI is a distributed personal AI runtime: you state a goal in words, PAI plans it as a graph of tasks, and runs them on
whichever of your devices (phone, desktop, server) can do the job.**

PAI is an *execution system*, not just a chatbot. Understanding, planning, authorization, device selection, plugins,
memory and voice are separate components, and the device that receives a request does not have to be the one that carries
it out. Every action passes authorization and consent checks before it runs.

The diagram below is illustrative; the capabilities PAI actually plans depend on the plugins installed and enabled.

```text
Phone: "open Spotify on my desktop and play something calm"
   │
   ▼
PAI backend ── plan ──► [desktop.app.open] → [screen.capture] → [input.click] → [chat.reply]
                                │
                      authorization + confirmation
                                │
                                ▼
                       Desktop device runs the plugins
```

## Contents

- [Screenshots](#screenshots)
- [Features and status](#features-and-status)
- [Architecture](#architecture)
- [Requirements and supported platforms](#requirements-and-supported-platforms)
- [Quick start](#quick-start)
- [Configuration](#configuration)
  - [Admin panel](#admin-panel)
  - [LLM providers, models and cost](#llm-providers-models-and-cost)
- [Usage](#usage)
- [Plugin system](#plugin-system)
- [Distributed execution](#distributed-execution)
- [Development setup](#development-setup)
- [Git contribution workflow](#git-contribution-workflow)
- [Testing](#testing)
- [Security and permissions](#security-and-permissions)
- [Releases and updates](#releases-and-updates)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Roadmap](#roadmap)
- [Contributing and license](#contributing-and-license)

## Screenshots

A tour of PAI in its default look, `quiet` (`appearance.look`; the other look is `hud`): the desktop app, the mobile
app, the web app and the admin panel.

![PAI: desktop app, mobile app, web app and admin panel](assets/quiet_look.gif)

The desktop and mobile frames are the app's golden test images (`frontend/test/goldens/quiet_*`), so they show the current
screens; the web and admin frames are screenshots in `assets/screens/` (`web_*.png`, `admin_*.png`). After regenerating the
goldens or replacing a screenshot, rebuild the GIF with `.venv/bin/python scripts/make_quiet_look_gif.py`.

## Features and status

"Implemented" means code and tests exist in this repository. It does not mean the feature has been proven in production:
the deployment guide for Google Cloud, for example, says its full flow has not been run end to end.

| Area | Status | Notes |
|------|--------|-------|
| Goal → plan → DAG execution | Implemented | An LLM turns a request into a validated dependency graph (`TaskSpec`s); `TaskRunner` executes it respecting `depends_on`, with retries, pause and cancel. |
| Fast chat path | Implemented, on by default | Small talk skips the planner LLM call (`orchestration.fast_chat_path`). |
| Multi-device routing | Implemented | Android, Linux desktop and server devices over WebSocket. |
| Plugins | Implemented | 12 plugins in `plugin_registry/plugins/`; native C-ABI plugins on Linux and Android. |
| Authorization, consent, audit log | Implemented | Policy + risk + per-action consent. See [Security](#security-and-permissions). |
| ReAct agents | Implemented | Long-running agents that observe, act and repeat (for example, drive an app through screenshots and input) using only the user's own capabilities and the same authorization path. Built-in `agent` plugin, off until a user enables it. |
| Realtime voice | Implemented | Streaming speech in and out over `WS /voice/stream`, with barge-in; AIRouter, OpenAI or free local engines. |
| Memory (short-term, episodic, vector, long-term, graph, procedural) | Implemented | All writes go through `MemoryGuard`, which stops tool or web text from becoming a "preference". Neo4j is optional. |
| Watchers, file transfer between devices | Implemented | `watch.create` (device agent only), `transfer.send`. |
| Cost tracking and per-user LLM usage limits | Implemented | Token, voice and credit tracking with prices from a model registry; monthly limits per account. |
| Admin panel and Settings editor with live reload | Implemented | Live DAGs, traces with token and cost charts, usage and credits, persistent event history. See [Admin panel](#admin-panel). |
| Signed automatic updates | Implemented, needs one-time key setup | Clients install nothing until a signing key is configured. See [Releases and updates](#releases-and-updates). |
| Flutter client (Android, Linux desktop) | Implemented | Also acts as a device that executes plugins. |
| GCP deployment | Experimental | [`docs/installation/deploy-gcp.md`](docs/installation/deploy-gcp.md) says it has not been run end to end. |
| Local-first sync, eval harness, temporal-graph memory | Planned | See [`TODO.md`](TODO.md). |

## Architecture

```mermaid
flowchart TD
    U["User goal (text or voice)"] --> FR{"FastRouter: chat or act?"}
    FR -- "chat" --> CP["Planner.chat_only_plan"]
    FR -- "act" --> GD["GoalDecomposer: LLM → TaskSpec DAG"]
    GD --> PV["PlanVerifier: capabilities exist, parameters match schema, confirmation from manifest"]
    CP --> ORCH
    PV --> ORCH["TaskOrchestrator"]

    subgraph ORCH_INNER ["Inside the orchestrator"]
        AUTH["AuthorizationManager: JWT → policy → consent → audit"]
        ROUTER["CapabilityRouter: capability → plugin → executor (device-aware, version-aware)"]
        SEL["DeviceSelector: best connected device"]
        RUN["TaskRunner / DAG: dependencies, retries, pause, cancel"]
        MEM["MemoryManager: recall + guarded writes"]
    end
    ORCH --- ORCH_INNER

    RUN --> EM["ExecutorManager"]
    EM --> DEV["DeviceExecutor: WebSocket invoke/result frames"]
    EM --> SRV["ServerExecutor: in-process Python plugins"]
    EM --> BLT["BuiltinExecutor: chat.reply, tasks, schedules, agents"]
    DEV --> D1["Phone / desktop device"]
    D1 --> RES["Results"]
    SRV --> RES
    BLT --> RES
    RES --> OUT["Streamed reply (sanitized) + task events"]
```

The routing step (`FastRouter`, `src/pai/orchestration/fast_route.py`) uses rules first and at most one small classifier
call; any doubt means "act". `TaskOrchestrator` owns context, the task runner and the event bus.

Other design points:

- Prompts are versioned Jinja2 templates in `prompts/`, rendered with `StrictUndefined`.
- Every LLM call goes through `PromptGuard`; streamed replies go through `StreamingSanitizer`; tool output is treated as
  untrusted data.
- `requires_confirmation` on a task comes from the plugin manifest, never from LLM output.

Conventions, "how do I add X" recipes and per-component rules live in [`CLAUDE.md`](CLAUDE.md), not here.

## Requirements and supported platforms

| Component | Requirement |
|-----------|-------------|
| Backend | Python ≥ 3.12 (`requires-python` in `pyproject.toml`) and [uv](https://docs.astral.sh/uv/). SQLite is the default database. |
| LLM | An API key for a supported provider (below). |
| Flutter client | Flutter SDK (the repo has `android`, `linux`, `macos`, `windows`, `ios` and `web` folders; only Android and Linux are covered by plugins). |
| Device agent | The separate `pai-device` package in `device/`, installable on its own (`pip install ./device`). |
| Optional services | NATS (pub/sub), Neo4j (knowledge graph), Redis (credentials appear in `example.env`), Docker. |

Plugin platform support (latest version of each plugin in `plugin_registry/plugins/`):

| Plugin | Linux | Android | Plugin | Linux | Android |
|--------|:----:|:------:|--------|:----:|:------:|
| `browser` | ✓ | | `device_info` | | ✓ |
| `camera` | | ✓ | `files` | ✓ | ✓ |
| `computer_control` | ✓ | ✓ | `input` | ✓ | |
| `contacts` | | ✓ | `location` | | ✓ |
| `desktop` | ✓ | | `phone` | | ✓ |
| `screen` | ✓ | | `shell` | ✓ | |

LLM providers (`LLMProviderName`): `airouter` (default gateway), `openai`, `gemini`, `openrouter`, `kimi`, `local`.
Only Linux and Android device paths are exercised by the plugin registry; macOS, Windows, iOS and web are untested here.

## Quick start

```bash
git clone https://github.com/ChethanPutran/PersonalAi-PAI.git
cd PersonalAi-PAI

uv sync                    # install locked dependencies into .venv
cp example.env .env        # then fill in the secrets (see Configuration)
uv run pai                 # start the API (host/port come from config/config.yaml; default 0.0.0.0:8000)
```

Generate the two required secrets (the server refuses a missing, placeholder or under-32-character JWT secret):

```bash
openssl rand -hex 32       # use for SECURITY__JWT_SECRET, and again for SECURITY__ENCRYPTION_KEY
```

Once running (default port):

| What | URL |
|------|-----|
| Swagger UI | `http://localhost:8000/docs` |
| Health | `http://localhost:8000/api/v1/system/health` |
| Admin panel | `http://localhost:8000/api/v1/system/admin` |

**First admin account.** List your email in `PAI_ADMIN_EMAILS` (comma-separated, in `.env`), register that email with
`POST /api/v1/auth/register`, and it is promoted to admin on next login.

**Flutter client**

```bash
cd frontend
flutter pub get
flutter run -d linux --dart-define=API_BASE_URL=http://<backend-host>:8000    # or an Android device id
```

The app reads `API_BASE_URL` at build time, falling back to an address saved in the app, then a platform default. On an
Android emulator the host machine is `10.0.2.2`.

**PAI Dev (desktop app from your checkout).** The installed desktop app follows releases (`pai-desktop-update`). To run
the code in this checkout next to it, add "PAI Dev" to the app menu once with `scripts/pai_dev_desktop.sh install`; each
start rebuilds the app (release build) only if something under `frontend/` changed since the last build, then opens it.
It runs under its own app id (`com.example.pai_mobile.dev`, window title "PAI (dev)"), so it has its own window, sign-in
and device id and never takes over the released app. Backend address: `PAI_DEV_API_BASE_URL` (default in the script), or
the server picked in the app. `scripts/pai_dev_desktop.sh build` forces a rebuild, `uninstall` removes it.

**Docker (optional).** `docker compose up -d --build` runs the backend image defined in `compose.yaml` (reads `.env`,
port 8000, health check on `/api/v1/system/health`). `compose.dev.yaml` mounts the source and reloads on save;
`compose.server.yaml` pulls a published image. `uv run pai` is the verified non-Docker path.

**Device agent.** `uv run pai` is the API. `pai-server` and `pai-device` belong to the separate device package; see
[`device/README.md`](device/README.md).

## Configuration

| File | Purpose |
|------|---------|
| `config/config.yaml` | Main non-secret configuration. Every key must match a field in `src/pai/config/`. |
| `config/models.yaml` | Model registry: which models exist, their capabilities (`tool_use`, `reasoning`, `vision`, context) and prices. |
| `config/overrides.yaml` | Written by the admin Settings page and merged over `config.yaml` at startup. Git-ignored; delete a key to fall back. |
| `.env` | Secrets only. Copy from `example.env`. |

Environment variables in `example.env` (values omitted here on purpose): `DATABASE__PASSWORD`, `REDIS__PASSWORD`,
`LLM_PROVIDERS__<ID>__API_KEY` (one per LLM provider, e.g. `LLM_PROVIDERS__AIROUTER__API_KEY`, `LLM_PROVIDERS__LOCAL__API_KEY`), `NATS__USERNAME` / `NATS__PASSWORD` / `NATS__TOKEN`, `NEO4J__USERNAME` / `NEO4J__PASSWORD`,
`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_DEFAULT_REGION`, `SECURITY__JWT_SECRET`, `SECURITY__ENCRYPTION_KEY`.
Also read by the code: `PAI_ADMIN_EMAILS`, `PAI_JWT_EXPIRES_MINUTES` (default 7 days) and, for the optional embedded device
agent, `PAI_EMBED_AGENT`, `PAI_BACKEND_URL`, `PAI_EMAIL`, `PAI_PASSWORD`. Nested settings use `__`, for example
`DATABASE__URL`, `LLM_PROVIDER__PROVIDER`, `LLM_PROVIDER__MODEL`.

```bash
uv run pai-validate-config      # check the YAML files without starting the server
```

- A typo is an error, not a silent no-op: unknown keys fail at startup (`pai.config.strict`) with a "did you mean…?" hint.
- **Models per role.** `llm_provider` sets the provider and default model; `llm_routes` sets a model per role
  (`planner`, `chat`, `agent`). `llm_pricing` overrides a registry price. Startup checks warn when a configured model is
  missing from `models.yaml` or lacks tool support for a role that needs it.
- **Credits.** Set `llm_cost.initial_credits_usd`, or set the balance from the admin panel (that wins until you reset it).
- **Cost and limits.** Every call is attributed to a user and recorded in a JSONL ledger. An admin sets a monthly USD limit
  per account (`PUT /system/users/{id}/usage-limit`); `llm_cost.default_user_limit_usd` is the fallback; users see their
  own figures at `GET /account/usage`.
- **Voice.** Configure engines under `voice:`. STT: `airouter`, `openai_realtime`, `openai_batch`, `vosk` (offline),
  `auto`. TTS: `airouter`, `openai`, `kokoro` (self-hosted), `piper` (offline), `espeak`, `auto`. Offline engines (Vosk, Moonshine, Piper): `uv sync --extra voice-local`.
  AIRouter speech uses the models and prices in `voice.speech_to_text.airouter` / `voice.text_to_speech.airouter` and `models.yaml`. Wire protocol:
  [`src/pai/voice/README.md`](src/pai/voice/README.md).
- **Admin panel and reload.** Settings edits are validated with the real config model and saved to `overrides.yaml`.
  `POST /system/reload` applies models/routes/prices, voice, starting credits and history retention to the running
  server; everything else is reported as needing a restart. Secrets are never shown or saved there.

### Admin panel

`/api/v1/system/admin` (admin users only):

| Page | What you get |
|------|--------------|
| Overview · Live DAGs · Active Tasks · Tasks | Runtime health, DAGs with per-node status and kill, task tables. DAG and event history is kept for `admin.history_retention_days` (default 7), so it survives restarts. |
| Traces | Span tree for each goal, with prompts and responses, tokens and cost per LLM call, the prompt split by part, and charts. |
| Usage & Cost | Credits remaining (settable), voice cost in real time, tokens and cost over time, per goal, per role/model, and a Models & prices table. |
| Events | Task and DAG events with history and live updates. |
| Devices · Plugins · Users | Management. |
| Settings | Every setting from the config schema: enums are dropdowns, each field shows its default and can be reset, secrets are locked. Saves to `config/overrides.yaml` after validating with the real config model. |
| Reload system | Applies saved settings to the running server without a restart or touching the admin session: models/routes/prices, voice, starting credits, history retention. Anything else is listed as "needs a restart". |

### LLM providers, models and cost

Providers: **AIRouter** (OpenAI-compatible gateway, default), OpenAI, Gemini, OpenRouter, Kimi. The code's provider enum
also lists `local`; this README does not cover it. Model ids are gateway slugs such as `anthropic/claude-haiku-5.5`; any id
is accepted, and `models.yaml` supplies prices and capabilities.

- Per-role models: a strong model for planning and agents, a fast one for chat (see `llm_routes`).
- Every call records tokens and cost (configured price, else the cost the gateway reports, else "unknown") to a JSONL
  ledger and deducts it from your credits. `GET /system/llm/usage` (admin) returns the totals.

## Usage

Send goals through the Flutter client, `POST /api/v1/chat/stream` (SSE) or the voice socket. Realistic requests, and what
PAI does with them depending on which plugins you have installed and enabled:

| You say | What happens |
|---------|--------------|
| "Hi, how are you?" | Fast chat path: one model call, reply streams back. |
| "Take a screenshot of my desktop" | Planned as a task for the `screen` plugin on the Linux device; high-risk capabilities ask for your approval first. |
| "Tell me when my training run finishes or fails" | `watch.create`; the device agent monitors a process or log and sends a notification. |
| "Send report.pdf to my phone" | `transfer.send` relays the file in checksummed chunks after you confirm. |

Chat also supports slash commands (for example `/usage`, which explains per-user limits); `GET /api/v1/chat/commands` lists
them. Slash commands call no model, so they keep working when a usage limit is reached.

## Plugin system

A plugin is a versioned directory with a declarative `manifest.json` and an `artifact/` folder; the manifest holds no code.

```text
plugin_registry/plugins/<id>/<version>/<platform>/
    manifest.json
    artifact/            # the only part that is packaged
    src/ CMakeLists.txt  # native sources, where applicable
```

A manifest declares the plugin's identity, runtime (`server` or device-side), platforms, and its capabilities. Each
capability declares a JSON Schema for parameters, a risk level, whether it needs confirmation, how long consent may be
remembered, and its task type (one-shot, long-running or stream). Native plugins load through a C-compatible ABI; the
Kotlin plugin API for Android lives in `plugin_registry/interface/kotlin/`.

To add a plugin:

1. Copy the layout of an existing plugin, or start from the minimal example in
   [`plugin_registry/README.md`](plugin_registry/README.md) (full field reference, parameters, risk, recipes).
2. Validate it (JSON Schema and Pydantic validation), and build native Linux plugins into their `artifact/` folders:
   ```bash
   uv run pai-validate-manifests plugin_registry/plugins
   plugin_registry/shared/build_linux.sh
   ```
3. Check version rules, then publish a change to an existing plugin as a new version:
   ```bash
   uv run pai-check-plugin-versions
   python scripts/bump_plugin.py desktop patch --summary "what changed"
   ```
   A plugin version that exists on `main` is immutable. A change needs a new version and a `changelog.summary`.
4. `src/pai/plugins/manifest.schema.json` mirrors the Pydantic models in `manifest_models.py`; change both together.

The `agent` plugin is built in (nothing to install, off until enabled). Contract for `computer_control`:
[`src/pai/agent/COMPUTER_CONTROL.md`](src/pai/agent/COMPUTER_CONTROL.md).

## Distributed execution

1. A device (the Flutter app, or the `pai-device` agent) logs in, registers with `POST /devices/register`, and keeps a
   WebSocket open to `/devices/{id}/ws`.
2. Plugins are installed per device. The backend sends install commands over the socket; the device downloads the
   artifact, verifies its sha256 and reports progress (`plugin.progress` frames). Installs are tracked operations with a
   stable status and error code.
3. When a plan runs, `CapabilityRouter` maps each task's capability to a plugin and executor, and `DeviceSelector` picks a
   connected device that has the plugin and the permissions it needs.
4. `DeviceExecutor` sends an `invoke` frame and waits for the `result` frame. The device re-checks permissions locally
   before executing.
5. Acting on a device from outside it (another device, the web, a schedule, an agent) needs that device's owner to switch
   on remote use. Both `allow_remote_invoke` and `allow_remote_install` are off by default.

Device-side details: [`device/README.md`](device/README.md).

## Development setup

```bash
uv sync                       # backend + dev dependencies
uv run pai                    # run the API
# or, with reload:
uv run uvicorn pai.server.app:create_app --factory --reload
```

- Frontend: see [Quick start](#quick-start); `cd frontend && flutter test` and `flutter analyze`.
- Device agent: `pip install ./device`, tests in `device/tests`.
- Helper scripts are in `scripts/` (`run_backend.sh`, `create_admin.sh`, `bump_plugin.py`, …). Some contain hard-coded
  local values (for example `scripts/run_frontend.sh`); read them before use.
- The CLI tools `pai-validate-config`, `pai-sync-versions`, `pai-check-plugin-versions`, `pai-package-plugin` and
  `pai-validate-manifests` need only a few light dependencies, so CI runs them without the full runtime.
- Add endpoints, capabilities, prompts, managers or memory types by following [`CLAUDE.md`](CLAUDE.md).

## Git contribution workflow

`voice-enabled-features` is the protected integration branch. Never commit or push to it directly: every change reaches it
through a reviewed pull request from a short-lived branch created from the latest `origin/voice-enabled-features`.

```bash
git status
git fetch origin
git switch --no-track -c feat/your-feature-name origin/voice-enabled-features
# work, then stage only the files that belong to the task
git add <relevant-files>
git commit -m "feat(plugins): add plugin health monitoring"
git push -u origin feat/your-feature-name
# open a PR with base: voice-enabled-features, compare: feat/your-feature-name
```

- Branch prefixes: `feat/`, `fix/`, `refactor/`, `perf/`, `docs/`, `test/`, `chore/`, `build/`, `ci/`.
- One task per branch and PR; never branch from another feature branch; never force-push shared branches.
- Commits and PR titles use Conventional Commits (`type(scope): description`), checked by `scripts/check_commit_msg.py` and
  the `commit-messages` workflow. Enable the local hook with
  `git config core.hooksPath .githooks && git config commit.template .gitmessage`.
- Required CI checks must pass before merge. After a merge run `git fetch --prune origin` and start the next task from the
  new `origin/voice-enabled-features`.

The full rules are in [`docs/developer_guides/contribution.md`](docs/developer_guides/contribution.md), which is the source of truth for this workflow.
The `main` branch is where release tags are cut (see [Releases and updates](#releases-and-updates)).

## Testing

```bash
# Backend: the same command CI uses for its main step
uv run pytest tests -q -p no:cacheprovider \
  --ignore=tests/leaks --ignore=tests/consent \
  --ignore=tests/memory/test_memory.py --ignore=tests/tasks/test_task_fail_undelivered.py

uv run pytest tests/consent -q -p no:cacheprovider    # own process: its conftest clashes with other directories
uv run pytest tests/leaks -q -p no:cacheprovider      # own process, nothing else running (measures memory growth)
uv run pytest device/tests -q                          # device agent
cd frontend && flutter test && flutter analyze         # Flutter
```

A quick subset with no external services:
`uv run pytest tests/prompts tests/security tests/utils/test_timezone.py tests/tasks/test_task_repository.py -q`.

**Known limitations, not new failures.** Earlier documentation stated that `tests/memory/test_memory.py` and
`tests/tasks/test_task_fail_undelivered.py` call APIs whose signatures changed and currently fail, and that one consent test
(`test_preflight_device_scope`) is order-dependent in full runs. CI ignores the first two files, and `tests/admin/test_admin_history.py`
has been reported flaky in `TODO.md`. `CLAUDE.md` and `TODO.md` say the stale tests were rewritten and that everything passes
in one process (`pytest tests device/tests`). These statements conflict and are unresolved (flagged for review); treat the CI commands as
authoritative. Admin UI JavaScript tests need Node.

**CI** (`.github/workflows`): `tests` (backend and admin UI unit tests), `versions` (version drift, config/YAML validity,
plugin release rules), `plugin-manifests` (schema, models, deterministic packaging), `release-plugin` (tag → GitHub
release), plus `commit-messages`, `update-tests`, `update-manifest`, `release-components`, `plugin-interface` and
`docker-backend`. Dependabot keeps actions and dependencies current.

Other validation: `uv run pai-validate-config`, `uv run pai-validate-manifests plugin_registry/plugins`,
`uv run pai-check-plugin-versions`.

## Security and permissions

> The package README at [`src/pai/security/README.md`](src/pai/security/README.md) describes the base authorization
> package as "not a production security boundary yet". Review it before exposing PAI beyond a trusted network.

- **Plan is not permission.** Each action passes the policy engine, risk level and consent checks, and every decision is
  written to the audit log.
- **Confirmation comes from the manifest**, never from LLM output. `shell.exec` is high risk and asks every time (or once
  per session for that exact command); shell commands are also checked against a prefix whitelist when the plan is
  validated and again at invoke time. It cannot be scheduled.
- **Keyboard and mouse control** is approved once per action by default (`security.authorization.input_grant_scope`).
- **Remote access is per device and off by default** (see [Distributed execution](#distributed-execution)).
- **Device-reported permissions are advisory**; the device re-checks before every invoke.
- **Memory writes** go through `MemoryGuard`; tool, web or assistant text cannot become a preference or fact. Reads are
  per user.
- **Voice** requests can never confirm a risky action by speech.
- **Agents** only use the user's own capabilities, through the same authorization path; they can never be granted `agent.*`
  or `chat.*`.
- **Secrets** live in `.env` and never appear in the admin Settings page or in `config/overrides.yaml`. The JWT secret has no default. The admin Settings page never shows or saves secrets.
  `SECURITY__ENCRYPTION_KEY` is required but nothing encrypts with it yet.

## Releases and updates

Three independent version axes are defined in one place, `[tool.pai.versions]` and `[tool.pai.plugins]` in
`pyproject.toml`: the **runtime**, the **manifest schema** range and the **app**. Do not edit the copies by hand.

```bash
uv run pai-sync-versions --write                              # update every copy (pai/version.py, pubspec.yaml, …)
uv run pai-check-plugin-versions                              # manifests valid; a released plugin version never changes
python scripts/bump_plugin.py desktop patch --summary "what changed"                   # publish a change as a NEW plugin version
uv run pai-package-plugin plugin/desktop/v1.2.0 --out dist    # what a release publishes
```

A plugin version that exists on `main` is immutable; a change is a new version with a `changelog.summary`. Pushing the tag
`plugin/<id>/v<version>` from `main` publishes the packages as a GitHub release (`release-plugin.yml`).

Release tags (workflows in `.github/workflows/`):

| Tag | Publishes |
|-----|-----------|
| `app/vX.Y.Z` | Android APK and Linux bundle (`release-components`) |
| `backend/vX.Y.Z` | OCI image on ghcr and a wheel bundle (`release-components`) |
| `agent/vX.Y.Z[-beta.N]` | Device agent wheel (`release-components`) |
| `plugin/<id>/vX.Y.Z` | Plugin packages (`release-plugin`) |

The channel comes from the version: `1.4.0` stable, `1.4.0-beta.N` beta, `1.4.0-dev.N` dev.

**Updates.** `update-manifest` collects component descriptors into Ed25519-signed per-channel manifests (rebuilt on release
events and weekly). Clients poll, verify the signature and each artifact's sha256 and size, install, check health and roll
back on failure. With no trusted public key configured, nothing is installed. The key must be generated and registered
once; follow [`device/src/pai_update/README.md`](device/src/pai_update/README.md). Whether this has been exercised end to
end on real devices is not documented, so treat it as unverified.

## Project structure

```text
src/pai/            backend (api, orchestration, planning, plugins, devices, executors, memory, voice, agent,
                    security, llm, config, storage, tasks, observability, server)
prompts/            versioned Jinja2 prompt templates
config/             config.yaml, models.yaml (and overrides.yaml, written by the admin panel)
plugin_registry/    plugins (manifests + native sources), shared build tooling, plugin tests
plugin_registry/interface/kotlin/   Kotlin plugin API for Android (Gradle project :plugin-api)
frontend/           Flutter app (Android, Linux, macOS, Windows, web)
tests/              per-area test folders (admin, config, llm, voice, plugins, tasks, security, …)
scripts/            helper scripts (bump_plugin.py, run_backend.sh, create_admin.sh, …)
docker/             Dockerfile and docker-compose.yml
docs/               user-facing and operational guides (see docs/README.md); designs are in design_docs/
```

## Documentation

| Topic | Where |
|-------|-------|
| Plugin format and authoring | [`plugin_registry/README.md`](plugin_registry/README.md) |
| Realtime voice protocol | [`src/pai/voice/README.md`](src/pai/voice/README.md) |
| Agents | [`src/pai/agent/README.md`](src/pai/agent/README.md) |
| Security model | [`src/pai/security/README.md`](src/pai/security/README.md) |
| Device agent | [`device/README.md`](device/README.md) |
| Flutter client | [`frontend/README.md`](frontend/README.md) |
| Run everything from source (server, agent, desktop, Android) | [`docs/getting_started/local-development.md`](docs/getting_started/local-development.md) |
| Configuration and secrets (what each setting and `.env` variable does) | [`docs/installation/configuration-and-secrets.md`](docs/installation/configuration-and-secrets.md) |
| Testing, known flaky areas and CI lessons | [`docs/developer_guides/testing.md`](docs/developer_guides/testing.md) |
| CI workflows (what each does, secrets, reading a failure) | [`docs/developer_guides/ci-workflows.md`](docs/developer_guides/ci-workflows.md) |
| Set up and test automatic updates | [`docs/installation/update-setup.md`](docs/installation/update-setup.md) |
| Deploy on a Google Cloud VM | [`docs/installation/deploy-gcp.md`](docs/installation/deploy-gcp.md) |
| All guides (index) | [`docs/README.md`](docs/README.md) |
| Architecture, designs and decisions | [`CLAUDE.md`](CLAUDE.md), [`design_docs/INDEX.md`](design_docs/INDEX.md) |

## License

[MIT](LICENSE) © 2026 Chethan

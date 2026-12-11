# App Factory and Lifespan

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-001 |
| Title | Application composition, startup order and bounded shutdown |
| Module | [09 API and server](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/server/test_app_startup.py` and `tests/leaks` (28 passed) on 2026-12-11 |
| Owner | API / server |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [api_routes_and_middleware.md](api_routes_and_middleware.md), [storage_and_migrations.md](storage_and_migrations.md), [../01_orchestration/README.md](../01_orchestration/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/main.py`, `src/pai/server/{app,factory,application,lifespan,shutdown}.py`, `src/pai/app_context.py` |

## 2. Problem Statement

One process must construct ~40 interdependent services, start them in a safe order, serve HTTP/WS, and stop without hanging or losing in-flight tasks.

## 3. Goals and Non-Goals

Goals: a single composition root; startup order that guarantees a live event bus before subscribers; shutdown in dependency order, each step time-bounded and non-raising, with a report. Non-goals: worker processes (one worker; `server.workers`), hot config reload (see settings reload in the admin doc).

## 4. Current Implementation

### 4.1 Entry points
- `pai` script -> `pai.main:main` (`pyproject.toml:90`): runs `uvicorn.run("pai.server.app:create_app", factory=True, access_log=False, timeout_graceful_shutdown=5, reload=config.server.reload, workers=...)`; rejects `reload` with `workers>1`. `config/config.yaml` sets `server.reload: true`.
- `pai.server.app.create_app()` (zero args) -> `create_application(load_config())`, so `uvicorn pai.server.app:create_app --factory` also works (CLAUDE.md) but then uvicorn's access log is ON (see authorization_review F9).

### 4.2 Composition (`factory.create_application`)
load config -> `configure_logging` -> `create_app_context(config)` (builds the event bus, `Database`, prompt registry, memory, device/security/plugin managers, LLM router + cost tracker + usage guard, planner, task manager, DAG scheduler, scheduler, orchestrator, agent runtime, watch/transfer/channel/terminal/managed-server services, documents, generation, web search, maps, notes, voice, updates, admin, admin AI; installs the built-in plugin set) -> `application.create_app`.
`create_app` calls `configure_jwt_secret(config.secrets.jwt_secret)` first (refuses a missing/placeholder/short secret), then adds middleware, handlers and routers.

Middleware order (`add_middleware` last = outermost): request -> `LoggingMiddleware` -> `CORSMiddleware` -> `AuthMiddleware` -> route. CORS is built from `api.cors.*`; the `enabled` flag is never read (F11).
`LoggingMiddleware` is a pure ASGI middleware (HTTP only; query-string secrets `token`, `access_token`, ... redacted). `AuthMiddleware` is `BaseHTTPMiddleware` and therefore does NOT run for WebSockets.

### 4.3 Lifespan startup order (`lifespan.py`)
1. Tracing: `TraceStore` start, `Tracer` set (previous tracer saved).
2. `context.database.initialize()` (create_all + `upgrade_schema`).
3. Event bus start (comment explains the old bug: bus was never started).
4. `StatusBridge` start; task-event log (`build_task_event_log`, JetStream with in-memory fallback) and `TaskEventPublisher`.
5. `orchestrator.initialize()`, then agents, watches, transfers, channels, terminal, managed servers (`initialize`), admin history.
6. `scheduler_service.start()`, `updates.initialize()`, `ResourceMonitor.start()`.
7. Embedded device agent: **commented out** (lines 124-134). `src/pai/agent_runtime.py` (`EmbeddedAgent`, `PAI_EMBED_AGENT`) exists but nothing starts it; the shutdown code still reads `app.state.embedded_agent` via `getattr` (None).
Numbering in the comments skips step 5 (cosmetic).

### 4.4 Shutdown
`context.shutting_down.set()`; then `run_step(report, name, fn, timeout=...)` for: voice (5s), admin (5s), terminal, channels, transfers, document uploads, managed servers, watches (5s each), agents (10s), resource monitor (2s), embedded agent (none), scheduler, updates, status bridge, task-event publisher and log, **orchestrator (30s)**, app session, trace store, database (5s). `run_step` catches `TimeoutError` and `Exception`, records `StepResult(name, ok, seconds, error)` and re-raises only `CancelledError`. Afterwards `leftover_task_names()` lists asyncio tasks still alive; `ShutdownReport.clean` -> info or error log; `app.state.shutdown_report` keeps it; `shutdown_logging()` last.

### 4.5 Context access
`PAIAppContext` is stored as `app.state.context` (11 uses in `src/`). Routes get it via `Depends(get_app_context)`. **CLAUDE.md says `request.app.state.ctx`: contradicted** (`grep state.ctx src/` finds nothing; `app_context.py:404-409` reads `state.context`).
`PAIAppContext.session` / `session_manager.factory()` are long-lived shared sessions held by the context (closed at shutdown as "app_session").

## 5. Status with evidence

| Claim | Evidence |
|---|---|
| Real app boots and stops cleanly with all managers wired | `tests/server/test_app_startup.py` passed |
| Shutdown is ordered/bounded and clean | `tests/leaks/test_shutdown_real_app.py` (28 passed in `tests/leaks`) |
| Public health is reachable for compose | `tests/server/test_public_health.py` |

## 6. Known Limitations

- `server.shutdown_timeout` (config, default 30) is defined at `config/models/app.py:31` and used nowhere; uvicorn gets a hardcoded 5 s.
- Embedded agent disabled (CLAUDE.md "Embedded device agent (optional)" and the `PAI_EMBED_AGENT` env vars have no effect on the server). Related: ISS-0023.
- `from select import select` in `api/dependencies.py` is shadowed by the sqlalchemy import (harmless dead import).
- `/system/health` returns a hardcoded `"version": "1.0.0"` (`routes/system.py:53`) rather than `pai.version`.

## 7. Tests

`tests/server/test_app_startup.py`, `tests/server/test_public_health.py`, `tests/leaks/*`. `run_step` and `ShutdownReport` are not referenced by any test (the real-app test checks leftover tasks, threads and fds independently).

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial audit document | Design documentation pass |

## Deep audit 2026-12-11

**ISS-0099 CONFIRMED:** `grep -rn "cors\.enabled\|shutdown_timeout" src` finds only the config model; `server/application.py:52-63` always installs `CORSMiddleware`. CORS itself behaves as configured (evil origin: 400, no allow header; `localhost:3000`: echoed with credentials, run). **ISS-0103 CONFIRMED:** `/system/health` and `/system/info` hard-code `"1.0.0"` (`routes/system.py:53,60`).

# 09 API and server

| Field | Value |
|---|---|
| Document ID | PAI-API-000 |
| Parent | [Design index](../INDEX.md) |
| Audit status | Audited 2026-12-11 (source read, route inventory generated from the FastAPI routers, tests run; see "What was NOT audited") |
| Implementation status | Implemented (storage backends partly Verified; the PostgreSQL paths could not be run, see below) |

## Responsibilities

- Build the FastAPI application (`create_application` -> `create_app_context` -> `create_app`), own its lifespan (ordered startup, ordered bounded shutdown with a report).
- Authenticate every HTTP request (`AuthMiddleware`: login JWT, device-scoped JWT, public allow-list) and give routes their `get_current_user` / `get_current_admin` dependencies; WebSockets authenticate themselves.
- Expose about 256 mounted HTTP/WS routes (24 router files), the public web pages (landing, chat, login, Settings, help) and the admin panel (static ES-module SPA + `/api/v1/admin/*` and `/api/v1/system/*`).
- Persist the main database (SQLAlchemy 2.0 async, PostgreSQL default, SQLite supported), add missing columns on start, copy SQLite -> PostgreSQL once.
- User accounts (register/login/profile/password/personalization) and the personalization block that reaches prompts.

## Packages / subpackages

| Path | Role |
|---|---|
| `src/pai/server/` | `factory.py` (composition root), `application.py` (middleware, routers), `lifespan.py`, `shutdown.py` (`run_step`, `ShutdownReport`), `app.py` (uvicorn `--factory` entry) |
| `src/pai/app_context.py` (root file, read only) | `PAIAppContext` dataclass and `create_app_context(config)`: wires ~40 managers/services; `get_app_context`, `get_ws_app_context` |
| `src/pai/api/dependencies.py`, `api/middleware/` | `get_db`, `get_current_user`, `get_current_admin`, `get_source_device_id`; `AuthMiddleware`, `LoggingMiddleware` |
| `src/pai/api/routes/` | 29 modules: 24 mounted routers, 4 unmounted (`audio`, `builds`, `files`, `metrics`), 1 helper (`task_stream`) |
| `src/pai/api/admin/` | admin service, history, events, demos, models, static SPA (`static/`) |
| `src/pai/api/user/` | static HTML pages for end users (`login`, `settings`, `chat`, `help`, `home`) |
| `src/pai/users/profile.py` | personalization model and prompt block |
| `src/pai/storage/` | `database.py`, `models.py` (18 tables), `migrations.py`, `sqlite_to_postgres.py`, `repositories/` (7 repos) |

## Documents

| Document | ID | Design status | Implementation status |
|---|---|---|---|
| [app_factory_and_lifespan.md](app_factory_and_lifespan.md) | PAI-API-001 | Approved (as built) | Implemented (Verified: `test_app_startup.py`, leak shutdown tests) |
| [api_routes_and_middleware.md](api_routes_and_middleware.md) | PAI-API-002 | Approved (as built) | Implemented; 4 unmounted dead router modules |
| [admin_panel.md](admin_panel.md) | PAI-API-003 | Approved (as built) | Implemented (Verified: Python and node tests) |
| [storage_and_migrations.md](storage_and_migrations.md) | PAI-API-004 | Approved (as built) | Partially implemented (add-column migrations only; no FK enforcement on SQLite) |
| [user_accounts_and_settings.md](user_accounts_and_settings.md) | PAI-API-005 | Approved (as built) | Implemented with gaps (no token revocation, open registration) |
| [authorization_review.md](authorization_review.md) | PAI-API-006 | Audit record | Findings, see doc |
| [saved_prompts.md](saved_prompts.md) | PAI-API-007 | Approved | Backend implemented |
| [backups.md](backups.md) | PAI-API-008 | Approved | Implemented (Verified: round-trip, route and node tests) |
| [chat_deletion.md](chat_deletion.md) | PAI-API-009 | Approved | Implemented (end-to-end test on the real app) |
| [admin_graph_layout.md](admin_graph_layout.md) | PAI-API-010 | Approved | Implemented (node tests, checked in headless Chrome) |

## Related ADRs

None yet. Candidates: SQLite vs PostgreSQL FK behaviour, JWT revocation, whether user registration should stay open.

## Test runs (2026-12-11)

- `.venv/bin/python -m pytest tests/server tests/storage tests/admin -q -p no:cacheprovider --ignore=tests/admin/test_admin_ai_live.py`: **297 passed, 1 failed** (`tests/storage/test_database_backends.py::test_health_reports_down_without_leaking_the_password`: `ModuleNotFoundError: asyncpg`; `pyproject.toml:27` lists `asyncpg>=0.29` but this venv lacks it: environment problem, not a code bug).
- `.venv/bin/python -m pytest tests/leaks -q -p no:cacheprovider`: 28 passed.
- `node --test tests/admin/js/*.test.mjs`: 140 tests, 134 pass, 0 fail (rest skipped).
- Not run: `tests/admin/test_admin_ai_live.py` (live), `tests/server/test_browser.sh`, `tests/admin/browser`, Flutter.

## Known gaps (details in the documents)

Summarised as API-F1..F12 in [authorization_review.md](authorization_review.md) and the feature docs: login tokens are not checked against the DB (deleted user keeps access up to 7 days) and are not revoked on password change; no rate limit on login; open self-registration; `/system/info` and `/system/status` reachable by any logged-in user; unmounted `audio`/`builds`/`files`/`metrics` routers (two would be unauthenticated if mounted); embedded agent disabled in lifespan though CLAUDE.md documents it; SQLite has no `PRAGMA foreign_keys`; deleting a user leaves most of their rows; `api.cors.enabled` and `server.shutdown_timeout` ignored.

## What was NOT audited

Business logic behind routes (owned by the other modules: devices 03, plugins 02, executors 06, memory 05, agents 11, voice 10, built-in plugins 12); `api/admin/static/js/*` beyond the node tests; the HTML of `settings.html`/`chat.html` (inline scripts, not reviewed for XSS); repositories line by line (only `UserRepository` and structure); PostgreSQL behaviour (no server available; `asyncpg` missing); `sqlite_to_postgres` end to end (only `_fix` is tested); Flutter.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited; feature documents PAI-API-001..006 written |

## Deep audit 2026-12-11

- Dynamic authorization results for this module: [../08_security/authorization_matrix_results.md](../08_security/authorization_matrix_results.md)

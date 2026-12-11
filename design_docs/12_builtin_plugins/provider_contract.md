# Service provider contract

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-007 |
| Title | `ServiceProvider`, `ProviderError` and `ProviderHealth` |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified: `tests/common/test_provider_contract.py` 12 tests passed 2026-12-11 |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [web_search](web_search.md), [maps](maps.md), [LLM and voice module (not yet written)](../10_llm_and_voice/README.md) |
| Implementation references | `src/pai/common/provider.py`, `websearch/providers/base.py`, `maps/providers/base.py`, `GET /admin/providers` |

## 2. Problem

Each outside service (search engines, map services, voice, generation) had its own missing-key text, HTTP error wording and health check.
One contract keeps messages safe to show and lets the admin panel list providers without calling them.

## 3. Current implementation

`ProviderError(RuntimeError)`: message safe to show the user (no key, URL or reply body). `ServiceProvider` has class attributes `name`, `needs_key`,
`kind`, `env_group`, `error_class`, `api_key` and three methods:
- `check()`: raises `error_class` when a key is needed and missing, naming the `.env` variable `<ENV_GROUP>__<NAME>_API_KEY`;
- `health()`: returns `ProviderHealth(provider, kind, configured, needs_key, detail)`; **never calls the service** (no quota spent, no query leaked);
- `describe_http_error(exc)`: one wording for "answered HTTP 503" and "could not be reached (ErrorType)".

Adopted by: `SearchProvider` (`SearchError`) and `MapsProvider` (`MapsError`) subclass `ServiceProvider` (only these two; `grep ServiceProvider src` finds just them and
`common/provider.py`). Voice and generation adopt only part of it: per commit `5b06ca4` their error types subclass `ProviderError` and their services expose `health()`
rows, but they are not `ServiceProvider` subclasses (not read by me; owned by the LLM/voice module). OCR and LLM providers do not use the contract (module docstring, commit message).
`GET /admin/providers` lists the active ones without keys (`test_the_admin_route_lists_the_active_providers_without_keys`; route `api/routes/admin.py:396`).

## 4. Status with evidence

Verified: `.venv/bin/python -m pytest tests/common -q -p no:cacheprovider` -> 204 passed (includes the 12 contract tests, together with the enum tests).

## 5. Known limitations

- `ServiceProvider._label()` special-cases only `search` (a no-op mapping): leftover indirection.
- `health()` reports "configured", not "reachable": a wrong key or an unreachable host shows as ready.
- LLM and OCR providers are outside the contract; their error wording differs.

## 6. Tests

`tests/common/test_provider_contract.py`.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

# pai-providers: the provider contract, failover chain and allowances as a standalone package

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-011 |
| Title | pai-providers: `ServiceProvider`, `ProviderError` / failure kinds, readiness, `ProviderChain` (circuit breaker, budget), `QuotaLedger` allowances and probes as an installable package that imports nothing from PAI |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-providers/tests`, the provider-using backend test directories) |
| Created / Updated | 2026-12-22 / 2026-12-22 |
| Version | 1.0 |
| Related | [provider_contract.md](provider_contract.md) (PAI-BIP-007), [provider_auto_failover.md](provider_auto_failover.md) (PAI-BIP-010), [pai_trace_package.md](../07_observability/pai_trace_package.md) (PAI-OBS-011, the same pattern) |
| Implementation references | `packages/pai-providers/` (`pyproject.toml`, `README.md`, `src/pai_providers/`, `tests/`), `src/pai/common/provider.py`, `src/pai/config/models/provider_order.py` |

## 2. Problem Statement

The provider contract (PAI-BIP-007) and auto mode (PAI-BIP-010: failover chain, circuit breaker, allowances) are generic: any
project that calls several interchangeable outside services needs them. They lived in `src/pai/common/provider.py` and
`provider_quota.py`, read their settings from `pai.config.models.provider_order` and named PAI's `.env` convention in the
missing-key text. The owner wants them usable in other projects.

## 3. Goals and Non-Goals

### Goals
- One installable package, `pai-providers` (import name `pai_providers`), depending only on `pai-trace`, `pydantic`, `httpx`
  and `loguru`.
- PAI keeps behaving exactly as before: same messages (`.env` variable names, "pick another provider in Settings"), same
  readiness, same chain, the same `provider.chain` span, the same config schema.
- Application conventions (key variable names and their wording) are supplied by the application.

### Non-Goals
- Publishing to PyPI (it installs from the repository path or git, see the package README).
- Moving PAI's provider families (`pai.maps`, `pai.websearch`, voice, generation, OCR), the admin probe/readiness routes or the
  `auto_order` validation and Settings schema hints (`provider_order.py`): they are PAI's.

## 4. Current Implementation

### 4.1 What moved
`src/pai/common/provider.py` (`git mv` to `pai_providers/chain.py`, then split) and `src/pai/common/provider_quota.py`
(`git mv` to `pai_providers/quota.py`); `AutoStrategy`, `QuotaPeriod` and `ProviderQuota` from
`pai/config/models/provider_order.py` to `pai_providers/settings.py`.

| Module | Holds |
|---|---|
| `errors.py` | `ProviderFailure`, `FAILOVER_FAILURES`, `CIRCUIT_FAILURES`, `OPEN_AT_ONCE_FAILURES`, `ProviderError`, `classify_status`, `classify_http_error` |
| `contract.py` | `ServiceProvider`, `ProviderHealth`, `ReadinessState`, `CircuitState`, `Readiness`, `ProviderMode`, `ProviderFamilyView` |
| `chain.py` | `ProviderChain`, `ChainResult`, `ChainAttempt`, `ChainSkip`, `auto_readiness_warning`, the circuit / budget constants |
| `quota.py` | `QuotaLedger`, `QuotaStatus` |
| `settings.py` | `AutoStrategy`, `QuotaPeriod`, `ProviderQuota` |
| `probe.py` | `ProviderProbes`, `ProbeResult`, `ProbeRateLimitedError` |

Everything is re-exported from `pai_providers`.

### 4.2 Ties removed
| Tie | Change |
|---|---|
| `ServiceProvider.key_env_var()` was PAI's `<ENV_GROUP>__<NAME>_API_KEY` | package default `key_env_template = "{group}_{name}_API_KEY"`; an application overrides the template or `key_env_var()` |
| missing-key text named `.env` and the Settings page | `missing_key_message()` / `missing_key_detail()`, overridable; the package says "Set <VAR>." |
| `provider_quota` / `provider` imported `pai.config.models.provider_order` | the three models live in `pai_providers.settings`; `provider_order` re-exports them (same classes, config validation unchanged) |
| `_label()` mapped `search` to `search` | removed (a no-op; PAI-BIP-007 listed it as leftover) |

### 4.3 PAI side
- `src/pai/common/provider.py` is now only PAI's `ServiceProvider(pai_providers.ServiceProvider)`: `key_env_var()` =
  `<env_group>__<NAME>_API_KEY` exactly as before, and the `.env` / Settings wording. Every PAI family base (maps, web search,
  generation, OCR, voice engines) subclasses it.
- Everything else is imported from `pai_providers` directly (no forwarding modules, so `monkeypatch` of
  `pai_providers.chain.get_tracer` hits the one real module).
- `pai.config.models.provider_order` keeps `AUTO`, the cooldown bounds, `check_auto_order`, `check_quotas` and the Settings
  schema hints, and re-exports `AutoStrategy` / `QuotaPeriod` / `ProviderQuota`.

### 4.4 Build and tooling
Same as pai-trace: uv workspace member and backend dependency (`uv.lock`), pytest `pythonpath`, CI installs
`./packages/pai-providers` after `./packages/pai-trace` wherever the backend is installed (tests, code-standards, versions,
plugin-manifests, release-plugin) and the tests cache key includes it; `docker/Dockerfile.backend`; ruff, format-new, mypy and
bandit paths; `scripts/run_tests_parallel.py` runs `packages/pai-providers/tests`.

## 8. Implementation Status

Implemented on branch `refactor/pai-providers-package`.

## 9. Testing and Validation

- `packages/pai-providers/tests` (a fake "weather" family, no network): failover on a provider failure and the result's
  `provider` / `tried`; no failover on `bad_request` or an error with no kind; a missing key skipped and named; every provider
  failing; circuit opened by 3 failures, cooling down, half-open trial; one 429 opens it at once; `run_on` without failover;
  one `provider.chain` span; allowances counted before the call and persisted, exhausted until the next day, failed calls
  counted, reserve and lapsed credits, weighted order keeps unmetered places; quota validation; application key naming;
  HTTP error classification without the URL; probes rate limited; no module imports `pai` / `pai_device` / `pai_update` (AST
  check and a clean subprocess import).
- PAI: `tests/common`, `tests/maps`, `tests/websearch`, `tests/voice`, `tests/generation`, `tests/documents`, `tests/config`,
  `tests/server`, `tests/admin`, `tests/alerts` unchanged in their assertions (one monkeypatch target renamed to
  `pai_providers.chain.get_tracer`).

## 10. Known Limitations and Future Work

- `ReadinessState.MISSING_URL`'s detail says "needs <setting> in Settings", a wording that suits an admin page; an application
  can override `readiness()` if it wants another.
- `ProviderFamilyView` / `ProviderMode` describe an operator view and are only used by PAI so far; they stay in the package
  because voice, generation and OCR build them next to the chain.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-22 | 1.0 | Initial document | Owner wants the provider chain and allowances in other projects |

## 12. References

`packages/pai-providers/README.md`, [pai_trace_package.md](../07_observability/pai_trace_package.md) (the first package moved
this way).

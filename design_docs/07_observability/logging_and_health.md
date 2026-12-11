# Logging, Resource Monitoring and Component Health

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-006 |
| Title | Loguru logging, resource monitor, system stats and health probes |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (read; only `ResourceMonitor` leak tests and parsers are covered here; see section 4) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [tracing_architecture.md](tracing_architecture.md); [memory_safety_guard.md](../05_memory_and_context/memory_safety_guard.md) (quarantine count on the health page) |
| Implementation references | `src/pai/observability/{logging,filters,resources,system_stats,component_health}.py`, `config/models/logging.py`, `config/models/resources.py`, `api/routes/admin.py:362-381` |

## 2. Current implementation

- **Logging** (`logging.py`, `configure_logging(LoggingConfig)`): Loguru sinks: terminal (level, colour, noise filter that suppresses authz and device chatter at or below `noise.terminal_cutoff`), `app.log` (DEBUG, everything except HTTP access), `debug.log` (only the "noise" records, for background activity), `http_access.log` (text, or `http_access.jsonl` serialized when `json_access`). Rotation 20 MB, retention 10 days, gzip. The standard library's root logger is routed into Loguru by `InterceptHandler`, with per-library WARNING/CRITICAL overrides from config. `shutdown_logging` removes sinks and restores the root logger (fixes the pytest memory-retention issue in CLAUDE.md "Tests"). No redaction is applied in this module (grep: no `redact` import): log lines are as the caller formatted them.
- **`filters.py` is dead code**: it duplicates `_is_noise`/`_terminal_filter`/`_debug_filter` from `logging.py` and nothing imports it (grep over `src` and `tests`).
- **Resource monitor** (`resources.py`): `collect(app_context)` returns a typed `ResourceSnapshot` (RSS/VMS/threads/fds/CPU seconds, asyncio tasks, GC counts, sizes of in-process collections: task store, running tasks, idempotency entries, event bus queue and subscriptions, tracer traces, memory quarantine log, DAG runs, voice sessions, short-term records, chat sessions, device connections). It never raises. `ResourceMonitor` (started in `server/lifespan.py:120`) logs a debug line every `interval_seconds` and warns when RSS rose on each of the last `window` samples by at least `growth_warn_mb`.
- **System stats** (`system_stats.py`): `SystemSampler` reads `/proc` for host CPU/memory, groups processes by component (`classify`), GPU use via `nvidia-smi` CSV parsing, and LLM server metrics from a vLLM-style `/metrics` endpoint. Served by the admin `system_stats` route (`api/routes/admin.py:362`).
- **Component health** (`component_health.py`, `collect_health`): one `Component` (`ok|degraded|down|unknown`, one-line summary, flat details) per event bus (degraded at >= 500 queued), task manager, DAG scheduler, voice, LLM router, memory manager (+ quarantine count), executors, database (`SELECT 1`, degraded >= 500 ms), device agents, LLM server; worst first. Each probe is wrapped so a failing probe reports `unknown` and cannot hide others. Read-only: it never calls an external service except the database `SELECT 1` and the LLM `/metrics`.

## 3. Status with evidence

Read in full. The tracing tests (`tests/observability`: 53 passed) do not cover logging, health or system stats; `tests/leaks` (resource growth) and any admin tests on the Resources page were not run in this pass. Partially Implemented is therefore a claim about verification, not about missing features.

## 4. Known limitations

- Logs are an unredacted channel: anything logged at DEBUG (retained 10 days in `app.log`/`debug.log`) is outside [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md).
- `filters.py` duplicates logic (see above); `logging.py` duplicates `_matches_*` helpers within itself.
- Health probes reach into private attributes of other managers (`bus._event_queue`, `tm._running_tasks`, `d.active_run_count`): a refactor there breaks the page silently as `unknown`.
- Process stats are Linux `/proc` based; other platforms report `None` for parts.

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

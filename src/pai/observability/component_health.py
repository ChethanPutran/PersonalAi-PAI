"""Health of every part of PAI, internal and external, for the admin Resources page.

Each probe returns one ``Component``: ``status`` is ok | degraded | down | unknown, ``summary`` is one plain line and
``details`` is a flat ``{label: value}`` map for the detail dialog. Read-only and defensive: a probe that cannot run
reports ``unknown`` and never raises, so one broken part cannot hide the others.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from pai.config.models.task_events import TaskEventsBackend
from pai.event_bus.task_log import TaskEventLog

OK, DEGRADED, DOWN, UNKNOWN = "ok", "degraded", "down", "unknown"
INTERNAL, EXTERNAL = "internal", "external"
EVENT_QUEUE_DEGRADED_DEPTH = 500  # queued events from which the bus counts as backed up
DB_ROUND_TRIP_DEGRADED_MS = 500
KV_CACHE_DEGRADED_PERCENT = 90
REQUESTS_WAITING_DEGRADED = 8
_ORDER = {DOWN: 0, DEGRADED: 1, UNKNOWN: 2, OK: 3}


def comp(
    cid: str, name: str, kind: str, status: str, summary: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "kind": kind,
        "status": status,
        "summary": summary,
        "details": {k: v for k, v in (details or {}).items() if v is not None},
    }


def _guard(cid: str, name: str, kind: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - a probe must never break the page
        return comp(cid, name, kind, UNKNOWN, "could not be checked", {"Error": str(exc)[:160]})


def _executors(orch: Any) -> list[dict[str, Any]]:
    out = []
    for e in orch.executor_manager.list():
        up = bool(e.running)
        out.append(
            comp(
                f"executor.{e.name}",
                f"Executor: {e.name}",
                INTERNAL,
                OK if up else DOWN,
                "running" if up else "stopped",
                {"Type": type(e).__name__},
            )
        )
    return out


def _event_bus(orch: Any) -> dict[str, Any]:
    bus = getattr(orch, "event_bus", None) or getattr(orch, "_event_bus", None)
    depth = bus._event_queue.qsize()
    subs = sum(len(v) for v in bus._subscriptions.values())
    status = OK if depth < EVENT_QUEUE_DEGRADED_DEPTH else DEGRADED
    return comp(
        "event_bus",
        "Event bus",
        INTERNAL,
        status,
        f"{depth} queued, {subs} subscribers",
        {"Queue depth": depth, "Subscribers": subs},
    )


def _task_events(log: TaskEventLog) -> dict[str, Any]:
    """Which task event log is really in use: after a fallback the configured one and the active one differ."""
    if log.fell_back:
        status, summary = DEGRADED, "JetStream unreachable at start: events are kept in memory only"
    elif log.backend is TaskEventsBackend.JETSTREAM:
        status, summary = OK, "durable (JetStream)"
    else:
        status, summary = OK, "in memory: lost on a restart"
    return comp("task_events", "Task event log", INTERNAL, status, summary, {"Backend": log.backend.value})


def _tasks(orch: Any) -> dict[str, Any]:
    tm = orch.task_manager
    running = len(tm._running_tasks)
    return comp(
        "task_manager",
        "Task manager",
        INTERNAL,
        OK,
        f"{running} running",
        {"Running tasks": running, "Paused tasks": len(tm._pause_events)},
    )


def _dags(orch: Any) -> dict[str, Any]:
    d = orch.dag_scheduler
    return comp(
        "dag_scheduler",
        "DAG scheduler",
        INTERNAL,
        OK,
        f"{d.active_run_count()} active runs",
        {"Active runs": d.active_run_count()},
    )


def _voice(voice: Any) -> dict[str, Any]:
    if voice is not None and voice.available:
        return comp(
            "voice",
            "Voice",
            INTERNAL,
            OK,
            f"{voice.active_sessions} sessions",
            {
                "Active sessions": voice.active_sessions,
                "STT": getattr(getattr(voice, "stt", None), "name", None),
                "TTS": getattr(getattr(voice, "tts", None), "name", None),
            },
        )
    reason = voice.unavailable_reason if voice is not None else "voice is not configured"
    return comp("voice", "Voice", INTERNAL, UNKNOWN, "off", {"Reason": reason})


def _llm_router(orch: Any) -> dict[str, Any]:
    llm = orch.planner.llm
    roles = {}
    for role in ("planner", "chat", "agent"):
        r = llm.resolve_route(role)
        roles[f"Route {role}"] = f"{getattr(r.provider, 'value', r.provider)} / {getattr(r.model, 'value', r.model)}"
    return comp(
        "llm_router",
        "LLM router",
        INTERNAL,
        OK,
        f"{len(llm._providers)} provider(s) loaded",
        {"Providers": ", ".join(sorted(llm._providers)), **roles},
    )


def _memory(orch: Any) -> dict[str, Any]:
    mm = orch.memory_manager
    up = bool(mm.is_initialized())
    return comp(
        "memory",
        "Memory manager",
        INTERNAL,
        OK if up else DOWN,
        "ready" if up else "not initialised",
        {"Quarantined items": len(getattr(mm, "quarantine_log", []) or [])},
    )


async def _database(orch: Any) -> dict[str, Any]:
    from sqlalchemy import text

    factory = getattr(orch.task_manager, "_session_factory", None)
    if factory is None:
        return comp("database", "Database", INTERNAL, UNKNOWN, "no session factory")
    t0 = time.perf_counter()
    try:
        async with factory() as session:
            await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - a failing query is reported as DOWN
        return comp("database", "Database", INTERNAL, DOWN, "query failed", {"Error": str(exc)[:160]})
    ms = (time.perf_counter() - t0) * 1000
    return comp(
        "database",
        "Database",
        INTERNAL,
        OK if ms < DB_ROUND_TRIP_DEGRADED_MS else DEGRADED,
        f"answers in {ms:.0f} ms",
        {"Round trip": f"{ms:.0f} ms"},
    )


async def _devices(orch: Any) -> dict[str, Any]:
    dm = orch.device_manager
    devices = await dm.registry.all()
    rows, up = [], 0
    for d in devices:
        on = await dm.is_connected(d.id)
        up += on
        seen = getattr(d, "last_seen", None)
        rows.append(
            f"{getattr(d, 'name', None) or d.id}: {'connected' if on else 'offline'}"
            f"{'' if on or not seen else ' (last seen ' + seen.isoformat(timespec='seconds') + ')'}"
        )
    status = UNKNOWN if not devices else OK if up else DEGRADED
    return comp(
        "devices",
        "Device agents (pai-device)",
        EXTERNAL,
        status,
        f"{up} of {len(devices)} connected",
        {"Connected": up, "Registered": len(devices), **{f"Device {i + 1}": r for i, r in enumerate(rows[:12])}},
    )


def _llm_server(sys_view: dict[str, Any]) -> dict[str, Any] | None:
    srv = sys_view.get("llm_server")
    if not srv:
        return None
    m = srv.get("metrics") or {}
    if not srv.get("reachable"):
        return comp("llm_server", "LLM server", EXTERNAL, DOWN, "no answer on /metrics", {"Model": srv.get("model")})
    kv = m.get("kv_cache_percent")
    status = (
        DEGRADED
        if (kv is not None and kv >= KV_CACHE_DEGRADED_PERCENT)
        or (m.get("requests_waiting") or 0) > REQUESTS_WAITING_DEGRADED
        else OK
    )
    return comp(
        "llm_server",
        "LLM server",
        EXTERNAL,
        status,
        f"{int(m.get('requests_running') or 0)} running, {int(m.get('requests_waiting') or 0)} waiting",
        {
            "Model": srv.get("model"),
            "Requests running": m.get("requests_running"),
            "Requests waiting": m.get("requests_waiting"),
            "KV cache used": None if kv is None else f"{kv:.0f} %",
        },
    )


async def collect_health(
    orch: Any, voice: Any, sys_view: dict[str, Any], task_events: TaskEventLog | None = None
) -> list[dict[str, Any]]:
    """Every component, worst first. `sys_view` is the SystemSampler output (it carries the LLM server probe)."""
    out: list[dict[str, Any]] = []
    for cid, name, fn in (
        ("event_bus", "Event bus", lambda: _event_bus(orch)),
        ("task_manager", "Task manager", lambda: _tasks(orch)),
        ("dag_scheduler", "DAG scheduler", lambda: _dags(orch)),
        ("voice", "Voice", lambda: _voice(voice)),
        ("llm_router", "LLM router", lambda: _llm_router(orch)),
        ("memory", "Memory manager", lambda: _memory(orch)),
    ):
        out.append(_guard(cid, name, INTERNAL, fn))
    if task_events is not None:
        out.append(_guard("task_events", "Task event log", INTERNAL, lambda: _task_events(task_events)))
    try:
        out.extend(_executors(orch))
    except Exception as exc:  # noqa: BLE001 - a probe must never break the page
        out.append(comp("executors", "Executors", INTERNAL, UNKNOWN, "could not be checked", {"Error": str(exc)[:160]}))
    for cid, name, kind, coro in (
        ("database", "Database", INTERNAL, _database),
        ("devices", "Device agents (pai-device)", EXTERNAL, _devices),
    ):
        try:
            out.append(await coro(orch))
        except Exception as exc:  # noqa: BLE001 - a probe must never break the page
            out.append(comp(cid, name, kind, UNKNOWN, "could not be checked", {"Error": str(exc)[:160]}))
    llm = _guard(
        "llm_server",
        "LLM server",
        EXTERNAL,
        lambda: (
            _llm_server(sys_view)
            or comp("llm_server", "LLM server", EXTERNAL, UNKNOWN, "local provider not configured")
        ),
    )
    out.append(llm)
    out.sort(key=lambda c: (_ORDER[c["status"]], c["kind"] != EXTERNAL, c["name"]))
    return out

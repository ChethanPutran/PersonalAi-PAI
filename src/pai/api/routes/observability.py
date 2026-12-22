"""Observability API — traces + SSE stream."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse

from pai.api.dependencies import get_current_admin
from pai.observability import get_tracer
from pai.observability.chain import TraceChain, build_chain

if TYPE_CHECKING:
    from pai_causal.graph import CausalGraph

router = APIRouter(prefix="/system/traces", tags=["observability"])


# ============================================================
# ROUTE ORDER — static paths MUST come before "/{trace_id}"
#   1. ""            (list)
#   2. "/stream"     (SSE)
#   3. "/{trace_id}" (detail — matches everything else)
# ============================================================


# ============================================================
# Trace listing
# ============================================================


async def _device_names(request: Request, device_ids: set[str]) -> dict[str, str]:
    """Names of the devices that sent the listed requests, from the device registry (best effort: an unknown or
    deleted device, or a server without a context, simply has no name and the list shows its id)."""
    context = getattr(request.app.state, "context", None)
    manager = getattr(getattr(context, "orchestrator", None), "device_manager", None)
    registry = getattr(manager, "registry", None)
    if registry is None:
        return {}
    names: dict[str, str] = {}
    for device_id in device_ids:
        device = await registry.get(device_id)
        if device is not None and device.name:
            names[device_id] = device.name
    return names


@router.get("", dependencies=[Depends(get_current_admin)])
async def list_traces(
    request: Request,
    user_id: str | None = Query(None),
    status: str | None = Query(None),
    has_error: bool | None = Query(None),
    has_llm: bool | None = Query(None),
    has_tool: bool | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    tracer = get_tracer()
    if tracer.store is None:
        return {"traces": [], "total": 0, "offset": offset}

    traces = tracer.store.list_traces(
        user_id=user_id,
        status=status,
        has_error=has_error,
        has_llm=has_llm,
        has_tool=has_tool,
        limit=limit,
        offset=offset,
    )
    total = tracer.store.count_traces(
        user_id=user_id, status=status, has_error=has_error, has_llm=has_llm, has_tool=has_tool
    )
    names = await _device_names(request, {t.device_id for t in traces if t.device_id})
    rows = [t.to_dict() | {"device_name": names.get(t.device_id, "")} for t in traces]
    return {
        "traces": rows,
        "total": total,
        "offset": offset,
    }


@router.get("/proposals", dependencies=[Depends(get_current_admin)])
async def proposal_outcomes(user_id: str | None = Query(None), limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
    """Proposed fixes that were shown to users (`/why`) and whether the same failure came back afterwards, judged from the
    most recent stored traces. In-memory: a restart forgets which proposals were shown. Nothing here executes a fix."""
    from pai.causal import LEDGER, build_graph

    tracer = get_tracer()
    if tracer.store is None:
        raise HTTPException(503, "tracing disabled")
    graphs = [
        build_graph(tracer.store.get_trace(s.trace_id)) for s in tracer.store.list_traces(user_id=user_id, limit=limit)
    ]
    return {
        "proposals": [r.to_dict() for r in LEDGER.records(user_id)],
        "outcomes": [o.to_dict() for o in LEDGER.evaluate(graphs, user_id)],
    }


# ============================================================
# SSE stream
# ============================================================


@router.get("/stream", dependencies=[Depends(get_current_admin)])
async def stream_events(request: Request) -> StreamingResponse:
    """Server-Sent Events stream of new trace events."""
    tracer = get_tracer()

    if tracer.store is None:

        async def _empty() -> AsyncIterator[bytes]:
            yield b": tracing disabled\n\n"

        return StreamingResponse(_empty(), media_type="text/event-stream")

    async def event_gen() -> AsyncIterator[bytes]:
        q = tracer.store.subscribe()
        try:
            yield b": connected\n\n"

            while True:
                # Three exit conditions, checked on every tick:
                #   1. Store shutting down (graceful)
                #   2. Client disconnected (via uvicorn's http.disconnect)
                #   3. Sentinel from TraceStore.stop()
                if tracer.store.is_shutting_down:
                    break
                if await request.is_disconnected():
                    break

                try:
                    ev = await asyncio.wait_for(q.get(), timeout=0.5)
                except TimeoutError:
                    yield b": keep-alive\n\n"
                    continue

                if ev is None:
                    break

                payload = json.dumps(ev.to_dict(), default=str)
                yield f"data: {payload}\n\n".encode()

        except asyncio.CancelledError:
            # uvicorn cancelled us during shutdown — propagate so
            # StreamingResponse runs its cleanup.
            raise
        finally:
            tracer.store.unsubscribe(q)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "close",  # ← prevents HTTP keep-alive reuse
        },
    )


# ============================================================
# Trace detail
# ============================================================


@router.get("/{trace_id}/export", dependencies=[Depends(get_current_admin)])
async def export_trace(trace_id: str) -> Response:
    """The whole trace as one downloadable JSON file, every value that was shown cut restored to its full text.

    For bug reports: summary + every event (spans, LLM calls, tool calls, device frames).
    """
    tracer = get_tracer()
    if tracer.store is None:
        raise HTTPException(503, "tracing disabled")
    summary = tracer.store.get_summary(trace_id)
    if summary is None:
        raise HTTPException(404, f"trace '{trace_id}' not found")
    store = tracer.store
    body = {
        "exported_at": time.time(),
        "summary": summary.to_dict(),
        "events": [store.restore_full(trace_id, e.to_dict()) for e in store.get_trace(trace_id)],
    }
    return Response(
        content=json.dumps(body, indent=2, default=str, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="pai-trace-{trace_id}.json"'},
    )


@router.get("/{trace_id}/full/{ref}", dependencies=[Depends(get_current_admin)])
async def get_full_value(trace_id: str, ref: str) -> dict[str, Any]:
    """The complete text of a value the trace shows cut (the marker ``…[+N, full:REF]`` carries REF)."""
    tracer = get_tracer()
    if tracer.store is None:
        raise HTTPException(503, "tracing disabled")
    text = tracer.store.get_blob(trace_id, ref)
    if text is None:
        raise HTTPException(404, "full value not available (older than this trace's stored data)")
    return {"trace_id": trace_id, "ref": ref, "text": text, "length": len(text)}


@router.get("/{trace_id}/chain", dependencies=[Depends(get_current_admin)])
async def get_trace_chain(trace_id: str) -> TraceChain:
    """The traces linked to this one (an agent's tool calls, an agent run the request started, the agent run a tool
    call belongs to), with their stored events, for the Traces overview. Read-only; bounded (pai.observability.chain)."""
    tracer = get_tracer()
    if tracer.store is None:
        raise HTTPException(503, "tracing disabled")
    if tracer.store.get_summary(trace_id) is None:
        raise HTTPException(404, f"trace '{trace_id}' not found")
    return build_chain(tracer.store, trace_id)


def _graph_of(trace_id: str) -> CausalGraph:
    from pai.causal import build_graph

    tracer = get_tracer()
    if tracer.store is None:
        raise HTTPException(503, "tracing disabled")
    if tracer.store.get_summary(trace_id) is None:
        raise HTTPException(404, f"trace '{trace_id}' not found")
    return build_graph(tracer.store.get_trace(trace_id))


@router.get("/{trace_id}/graph", dependencies=[Depends(get_current_admin)])
async def get_trace_graph(trace_id: str) -> dict[str, Any]:
    """The causal graph of one request (nodes, edges with their evidence level), size-bounded. Built on demand from
    the stored trace; nothing is cached or written."""
    from pai_causal.view import graph_view

    return graph_view(_graph_of(trace_id))


@router.get("/{trace_id}/diagnose", dependencies=[Depends(get_current_admin)])
async def diagnose_trace(trace_id: str, failure_id: str | None = Query(None)) -> dict[str, Any]:
    """Why did this request fail? Deterministic root-cause analysis (pai.causal.analyzer), no model call."""
    from pai.causal import diagnose, propose
    from pai_causal.view import diagnosis_view

    graph = _graph_of(trace_id)
    diagnosis = diagnose(graph, failure_id)
    return {**diagnosis_view(diagnosis), "proposals": [p.to_dict() for p in propose(graph, diagnosis)]}


@router.get("/{trace_id}/replay", dependencies=[Depends(get_current_admin)])
async def replay_trace(trace_id: str, probe: list[str] = Query(default_factory=list)) -> dict[str, Any]:
    """Replay the router's recorded decisions and test what a change would have done (pai.causal.replay).

    `probe=kind:device[:plugin]` (repeatable; kinds: grant_permission, device_online, install_plugin) asks "would a target
    have been found if ...". Read-only and side-effect free: it works on the stored trace as data, executes no capability,
    calls no model, opens no connection and writes nothing (not memory, not the trace). Admin only.
    """
    from pai.causal import Probe, diagnose, run_replay
    from pai_causal.view import diagnosis_view

    try:
        probes = [Probe.parse(p) for p in probe[:10]]
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    graph = _graph_of(trace_id)
    diagnosis = diagnose(graph, annotate=True)
    report = run_replay(graph, diagnosis, probes)
    return {"diagnosis": diagnosis_view(diagnosis), "replay": report.to_dict()}


@router.get("/{trace_id}", dependencies=[Depends(get_current_admin)])
async def get_trace(trace_id: str) -> dict[str, Any]:
    tracer = get_tracer()
    if tracer.store is None:
        raise HTTPException(503, "tracing disabled")

    summary = tracer.store.get_summary(trace_id)
    if summary is None:
        raise HTTPException(404, f"trace '{trace_id}' not found")

    events = tracer.store.get_trace(trace_id)
    return {
        "summary": summary.to_dict(),
        "events": [e.to_dict() for e in events],
    }

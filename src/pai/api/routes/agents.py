"""Agents API: start a long-running agent, talk to it live, watch it work.

    POST   /agents                  start (goal + the capabilities it may use)
    GET    /agents                  list mine
    GET    /agents/{id}             state + progress
    POST   /agents/{id}/messages    say something to it (answers its question or changes course)
    POST   /agents/{id}/pause|resume|cancel
    GET    /agents/{id}/events      SSE: replay (Last-Event-ID / ?after=) then live
    WS     /agents/{id}/ws          both ways: events out, messages/commands in

Everything is scoped to the caller; another user's agent is a plain 404.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from pai.agent.errors import AgentError, AgentLimitError, AgentNotFound, AgentSpawnError, AgentStateError
from pai.agent.models import AgentInfo, AgentLimits, AgentSpec, AgentState
from pai.agent.plugin import AGENT_PLUGIN_DISABLED_MESSAGE, AGENT_PLUGIN_ID
from pai.agent.runtime import AgentRuntime
from pai.api.dependencies import get_current_user, get_source_device_id
from pai.api.routes.task_stream import session_owned_by_other
from pai.api.stream_stop import wait_or_stop
from pai.app_context import PAIAppContext, get_app_context
from pai.security.tokens.login_revocation import authenticate_login_token

router = APIRouter(prefix="/agents", tags=["agents"])

SSE_KEEPALIVE_SECONDS = 15.0
WS_UNAUTHORIZED = 4401
WS_NOT_FOUND = 4404
WS_UNAVAILABLE = 4503


class SpawnRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)
    tools: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="Capability ids or prefix globs ('browser.*') the agent may use. "
        "Empty or ['auto']: the server picks the ones that fit the goal.",
    )
    name: str | None = Field(default=None, max_length=80)
    device_id: str | None = None
    session_id: str | None = None
    max_steps: int | None = Field(default=None, ge=1, le=100)
    max_runtime_seconds: float | None = Field(default=None, gt=0, le=4 * 3600)


class MessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def _runtime(context: PAIAppContext) -> AgentRuntime:
    if context.agents is None:
        raise HTTPException(503, "agents are not available on this server")
    return context.agents


def _http(exc: AgentError) -> HTTPException:
    code = {AgentNotFound: 404, AgentLimitError: 429, AgentSpawnError: 422, AgentStateError: 409}.get(type(exc), 400)
    return HTTPException(code, str(exc))


@router.post("", status_code=201, response_model=AgentInfo)
async def start_agent(
    body: SpawnRequest,
    user_id: str = Depends(get_current_user),
    source_device_id: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> AgentInfo:
    if not await context.orchestrator.plugin_manager.is_enabled_for_user(user_id, AGENT_PLUGIN_ID):
        raise HTTPException(403, detail={"code": "agent_plugin_disabled", "message": AGENT_PLUGIN_DISABLED_MESSAGE})
    limits: dict[str, Any] = {
        k: v
        for k, v in (("max_steps", body.max_steps), ("max_runtime_seconds", body.max_runtime_seconds))
        if v is not None
    }
    runtime = _runtime(context)
    tools = [t for t in body.tools if t.strip()]
    if not tools or [t.strip().lower() for t in tools] == ["auto"]:
        tools = await runtime.suggest_tools(user_id, body.goal)
        if not tools:
            raise HTTPException(422, "no tools are available to this agent: enable a plugin first")
    try:
        spec = AgentSpec(
            goal=body.goal,
            tools=tools,
            name=body.name,
            # a device named in the request wins; else the one the request came from
            device_id=body.device_id or source_device_id,
            origin_device_id=source_device_id,
            limits=AgentLimits(**limits),
        )
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.session_id and await session_owned_by_other(context, body.session_id, user_id):
        raise HTTPException(403, "Session belongs to another user")  # ISS-0435
    try:
        return await runtime.spawn(user_id, spec, session_id=body.session_id)
    except AgentError as exc:
        raise _http(exc) from exc


class SuggestRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)


@router.get("/tools")
async def list_tools(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """What an agent can be given (for a picker). Agents can never get agent.* or chat.*."""
    return {"tools": await _runtime(context).available_tools(user_id)}


@router.post("/suggest-tools")
async def suggest_tools(
    body: SuggestRequest, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """The tools the server would give an agent for this goal (what ``tools: ['auto']`` resolves to)."""
    return {"tools": await _runtime(context).suggest_tools(user_id, body.goal)}


@router.get("", response_model=list[AgentInfo])
async def list_agents(
    state: AgentState | None = None,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> list[AgentInfo]:
    return _runtime(context).list(user_id, state)


@router.get("/{agent_id}", response_model=AgentInfo)
async def get_agent(
    agent_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> AgentInfo:
    try:
        return _runtime(context).info(user_id, agent_id)
    except AgentError as exc:
        raise _http(exc) from exc


@router.post("/{agent_id}/messages", status_code=202)
async def message_agent(
    agent_id: str,
    body: MessageRequest,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    try:
        await _runtime(context).send(user_id, agent_id, body.text)
    except AgentError as exc:
        raise _http(exc) from exc
    return {"delivered": True}


async def _control(action: str, agent_id: str, user_id: str, context: PAIAppContext) -> AgentInfo:
    runtime = _runtime(context)
    try:
        return await getattr(runtime, action)(user_id, agent_id)
    except AgentError as exc:
        raise _http(exc) from exc


@router.post("/{agent_id}/pause", response_model=AgentInfo)
async def pause_agent(
    agent_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> AgentInfo:
    return await _control("pause", agent_id, user_id, context)


@router.post("/{agent_id}/resume", response_model=AgentInfo)
async def resume_agent(
    agent_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> AgentInfo:
    return await _control("resume", agent_id, user_id, context)


@router.post("/{agent_id}/cancel", response_model=AgentInfo)
async def cancel_agent(
    agent_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> AgentInfo:
    return await _control("cancel", agent_id, user_id, context)


@router.get("/{agent_id}/log")
async def agent_log(
    agent_id: str,
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Plain JSON snapshot of the events after ``after`` (for clients that poll instead of streaming)."""
    try:
        events = _runtime(context).events(user_id, agent_id, after=after, limit=limit)
    except AgentError as exc:
        raise _http(exc) from exc
    return {"events": [e.wire() for e in events], "last_seq": events[-1].seq if events else after}


@router.get("/{agent_id}/events")
async def agent_events(
    agent_id: str,
    request: Request,
    after: int | None = Query(default=None, ge=0, description="Resume after this seq (same as Last-Event-ID)"),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> StreamingResponse:
    try:
        log = _runtime(context).log(user_id, agent_id)
    except AgentError as exc:
        raise _http(exc) from exc
    cursor = after if after is not None else int(last_event_id) if (last_event_id or "").isdigit() else 0

    async def frames() -> AsyncIterator[str]:
        nonlocal cursor
        stop = context.shutting_down
        while not stop.is_set() and not await request.is_disconnected():
            # The shutdown event wakes this wait at once (ISS-0445); ``None`` from the log itself = finished.
            batch = await wait_or_stop(log.next_batch(cursor, timeout=SSE_KEEPALIVE_SECONDS), timeout=None, stop=stop)
            if stop.is_set():
                return
            if batch is None:
                return  # finished and fully delivered
            if not batch:
                yield ": keep-alive\n\n"
                continue
            for event in batch:
                cursor = event.seq
                yield f"id: {event.seq}\nevent: {event.kind.value}\ndata: {json.dumps(event.wire(), default=str)}\n\n"

    return StreamingResponse(
        frames(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.websocket("/{agent_id}/ws")
async def agent_ws(websocket: WebSocket, agent_id: str) -> None:
    """Talk to the agent. Server -> client: events (``{"seq", "kind", ...}``). Client -> server:
    ``{"type": "message", "text": "..."}``, ``{"type": "pause"|"resume"|"cancel"}``, ``{"type": "ping"}``.
    Reconnect with ``?after=<last seq>`` to replay what was missed."""
    # Signature, expiry AND revocation (password changed or account deleted since: F-SEC-A7, ISS-0429).
    user_id = await authenticate_login_token(websocket.app.state.context, websocket.query_params.get("token"))
    if not user_id:
        await websocket.close(code=WS_UNAUTHORIZED)
        return
    context: PAIAppContext = websocket.app.state.context
    if context.agents is None:
        await websocket.close(code=WS_UNAVAILABLE)
        return
    try:
        log = context.agents.log(user_id, agent_id)
    except AgentNotFound:
        await websocket.close(code=WS_NOT_FOUND)
        return

    await websocket.accept()
    after = websocket.query_params.get("after", "0")
    cursor = int(after) if after.isdigit() else 0

    async def pump() -> None:
        nonlocal cursor
        stop = context.shutting_down
        while not stop.is_set():
            batch = await wait_or_stop(log.next_batch(cursor, timeout=SSE_KEEPALIVE_SECONDS), timeout=None, stop=stop)
            if stop.is_set():
                return
            if batch is None:
                await websocket.send_json({"kind": "closed"})
                return
            for event in batch:
                cursor = event.seq
                await websocket.send_json(event.wire())

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            frame = await websocket.receive_json()
            kind = frame.get("type") if isinstance(frame, dict) else None
            try:
                if kind == "message":
                    await context.agents.send(user_id, agent_id, str(frame.get("text") or ""))
                elif kind in ("pause", "resume", "cancel"):
                    await getattr(context.agents, kind)(user_id, agent_id)
                elif kind == "ping":
                    await websocket.send_json({"kind": "pong"})
                else:
                    await websocket.send_json({"kind": "error", "detail": f"unknown frame type {kind!r}"})
            except (AgentError, ValueError) as exc:
                await websocket.send_json({"kind": "error", "detail": str(exc)})
    except Exception as exc:  # noqa: BLE001 - disconnect / bad frame: just stop
        logger.debug("agent websocket ended: {}", exc)
    finally:
        pump_task.cancel()
        await asyncio.gather(pump_task, return_exceptions=True)  # no "exception never retrieved" noise
        with contextlib.suppress(Exception):  # the socket may already be gone
            await websocket.close()

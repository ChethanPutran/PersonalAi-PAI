"""API Routes - Tasks management."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from pai.api.dependencies import get_current_user
from pai.api.routes.consents import GrantOut
from pai.api.routes.system import _serialize_task
from pai.api.routes.task_stream import (
    SessionEventStream,
    StreamAccess,
    check_stream_access,
    parse_resume_point,
    sse_events,
    user_task_sse,
)
from pai.app_context import PAIAppContext, get_app_context, get_orchestrator
from pai.common.enums.permission import ConsentScope
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.dag_models import CancelOutcome
from pai.security.consent.models import ConsentError, GrantRequest
from pai.security.tokens.stream_ticket import authenticate_stream
from pai.tasks.lifecycle import InvalidTaskTransition, TaskControlError
from pai.tasks.models import CONFIRMATION_DENIED, Task, TaskStatus
from pai.tasks.store import TaskNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tasks", tags=["tasks"])


# ============================================================
# Helpers
# ============================================================


class ControlErrorBody(BaseModel):
    """Body of a 409 from pause / resume / cancel: ``{"detail": {"code", "message"}}``.

    code: ``invalid_state`` | ``control_not_supported`` | ``control_not_acknowledged``.
    """

    code: str
    message: str


def _control_conflict(exc: InvalidTaskTransition) -> HTTPException:
    code = getattr(exc, "code", "invalid_state")
    message = getattr(exc, "message", None) or str(exc)
    return HTTPException(409, detail=ControlErrorBody(code=code, message=message).model_dump())


async def _require_owned_task(
    task_id: str,
    user_id: str,
    orchestrator: TaskOrchestrator,
) -> Task:
    """Fetch `task_id` and verify the caller owns it.

    Returns the Task if the caller may access it.
    Raises 404 if it doesn't exist OR belongs to someone else, so a
    caller cannot tell the two apart by probing ids.
    """
    try:
        task = await orchestrator.task_manager.get(task_id)
    except TaskNotFoundError:  # the manager raises for an unknown id; without this it was a 500
        task = None
    if task is None:
        raise HTTPException(404, "Task not found")
    if not task.user_id or task.user_id != user_id:  # an ownerless task belongs to no caller (fail closed)
        raise HTTPException(404, "Task not found")
    return task


# ============================================================
# List
# ============================================================


@router.get("")
async def list_tasks(
    status: str | None = None,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """List tasks belonging to the authenticated user.

    Optional `?status=running` filter — must match a `TaskStatus`
    value or the route 400s. The previous version accepted a bare
    string, so `?status=RUNNING` (wrong case) or `?status=garbage`
    silently passed through to the store, which returned an empty
    list instead of telling the caller the filter was invalid.
    """
    parsed_status: TaskStatus | None = None
    if status:
        try:
            parsed_status = TaskStatus(status)
        except ValueError as exc:
            raise HTTPException(
                400,
                f"Unknown status {status!r}. Valid values: {[s.value for s in TaskStatus]}",
            ) from exc

    tm = orchestrator.task_manager
    try:
        # Was `tm.list_tasks(status=None, user_id=user_id)` — list_tasks()
        # never accepted user_id, so the call raised TypeError, the route
        # raised 500, and the Flutter TasksScreen swallowed the exception
        # and rendered an empty list. `list()` is the user-scoped method.
        raw = await tm.list(
            status=parsed_status,
            user_id=user_id,
        )
    except Exception as exc:
        logger.exception("list_tasks failed for user %s", user_id)
        raise HTTPException(500, f"Failed to list tasks: {exc}") from exc

    return {"tasks": [_serialize_task(t) for t in (raw or [])]}


# ============================================================
# Get
# ============================================================

# ============================================================
# Per-user live task events (SSE) — MUST stay above "/{task_id}"
# ============================================================


@router.get("/events")
async def user_task_events(
    request: Request,
    after: int | None = Query(default=None, ge=0, description="Resume after this seq (same as Last-Event-ID)"),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> StreamingResponse:
    """Every ``task.*`` / ``dag.*`` event of the CALLER's tasks, as ``text/event-stream``.

    Frames: ``ready`` (live; ``seq`` = newest), ``resync`` (events were lost: reload the list
    once), then the events themselves; ``id:`` is a per-user sequence number, so a reconnect
    with ``Last-Event-ID`` (or ``?after=``) replays exactly what was missed. A ``: keep-alive``
    comment is sent every 15 s. Auth: ``Authorization: Bearer`` only (no query token).
    """
    if not request.headers.get("authorization", "").startswith("Bearer "):
        raise HTTPException(401, "Bearer token required")
    log = getattr(context, "task_events", None)
    if log is None:
        raise HTTPException(503, "Task event stream unavailable")
    resume = parse_resume_point(last_event_id, after)

    async def body() -> AsyncIterator[str]:
        async for chunk in user_task_sse(
            log,
            user_id,
            resume,
            is_disconnected=request.is_disconnected,
            stop=_shutdown_event(context),
        ):
            yield chunk

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.get("/{task_id}")
async def get_task(
    task_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Get task details. Enforces ownership."""
    task = await _require_owned_task(task_id, user_id, orchestrator)
    return {"task": _serialize_task(task)}


@router.get("/{task_id}/attempts")
async def get_task_attempts(
    task_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Every attempt of the task, oldest first: how it ended, why it failed (class, error, whether it may have run),
    where it ran, and what it produced (output, its hash and size). Enforces ownership like `GET /tasks/{id}`."""
    await _require_owned_task(task_id, user_id, orchestrator)
    repo = getattr(orchestrator.task_manager, "attempt_repo", None)
    if repo is None:
        raise HTTPException(503, "attempts are not recorded on this server")
    attempts = await repo.for_task(task_id, user_id=user_id)
    return {"task_id": task_id, "attempts": attempts, "count": len(attempts)}


# ============================================================
# Pause / resume / cancel
# ============================================================


@router.post("/{task_id}/pause")
async def pause_task(
    task_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Pause a task. Only the owner may pause."""
    await _require_owned_task(task_id, user_id, orchestrator)

    try:
        task = await orchestrator.task_manager.pause(task_id)
    except InvalidTaskTransition as exc:
        # Wrong state, or the capability can't pause / the device didn't acknowledge.
        # 409 with a machine-readable code so the client can say why.
        raise _control_conflict(exc) from exc
    except Exception as exc:
        logger.exception("pause failed for task %s", task_id)
        raise HTTPException(500, f"Pause failed: {exc}") from exc

    if task is None:
        raise HTTPException(404, "Task not found")
    return _serialize_task(task)


@router.post("/{task_id}/resume")
async def resume_task(
    task_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Resume a paused task. Only the owner may resume."""
    await _require_owned_task(task_id, user_id, orchestrator)

    try:
        task = await orchestrator.task_manager.resume(task_id)
    except InvalidTaskTransition as exc:
        raise _control_conflict(exc) from exc
    except Exception as exc:
        logger.exception("resume failed for task %s", task_id)
        raise HTTPException(500, f"Resume failed: {exc}") from exc

    if task is None:
        raise HTTPException(404, "Task not found")
    return _serialize_task(task)


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Cancel a task. Only the owner may cancel.

    Note the `await` below — the previous version did
    `task = orchestrator.task_manager.cancel(task_id)` without it, which
    assigned a coroutine object to `task`, then the truthiness check on
    that coroutine passed, and FastAPI tried to serialize a coroutine as
    the response body — silently producing `{}` or erroring during JSON
    encoding depending on the FastAPI version.
    """
    await _require_owned_task(task_id, user_id, orchestrator)

    try:
        task = await orchestrator.task_manager.cancel(task_id)
    except InvalidTaskTransition as exc:
        raise _control_conflict(exc) from exc
    except Exception as exc:
        logger.exception("cancel failed for task %s", task_id)
        raise HTTPException(500, f"Cancel failed: {exc}") from exc

    if task is None:
        raise HTTPException(404, "Task not found")
    return _serialize_task(task)


@router.post("/{task_id}/retry")
async def retry_task(
    task_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Retry a FAILED task (grants one more attempt). Only the owner may retry."""
    await _require_owned_task(task_id, user_id, orchestrator)
    try:
        task = await orchestrator.task_manager.retry(task_id)
    except InvalidTaskTransition as exc:
        raise HTTPException(409, str(exc)) from exc
    return _serialize_task(task)


# ============================================================
# Kill ONE task of a running DAG (independent tasks keep running)
# ============================================================


class DagTaskCancelResponse(BaseModel):
    request_id: str
    task_id: str
    outcome: CancelOutcome


@router.post("/dag/{request_id}/tasks/{spec_id}/cancel", response_model=DagTaskCancelResponse)
async def cancel_dag_task(
    request_id: str,
    spec_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> DagTaskCancelResponse:
    dag = orchestrator.dag_scheduler
    owner = dag.owner_of(request_id)
    if owner is None:
        raise HTTPException(404, "No running plan with that request id")
    if owner != user_id:
        raise HTTPException(404, "No running plan with that request id")
    outcome = await dag.cancel(request_id, spec_id)
    if outcome == CancelOutcome.NOT_FOUND:
        raise HTTPException(404, "Task not found in plan")
    if outcome == CancelOutcome.NOT_CANCELLABLE:
        raise HTTPException(
            409,
            detail=ControlErrorBody(
                code="control_not_supported", message="This action can't be cancelled once it has started."
            ).model_dump(),
        )
    return DagTaskCancelResponse(request_id=request_id, task_id=spec_id, outcome=outcome)


class RequestCancelResponse(BaseModel):
    request_id: str
    cancelled_pending: int = 0
    cancelled_running: int = 0
    not_cancellable: int = 0
    already_finished: int = 0


@router.post("/dag/{request_id}/cancel", response_model=RequestCancelResponse)
async def cancel_dag_request(
    request_id: str,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> RequestCancelResponse:
    """Cancel a WHOLE running request: steps not started never start, running steps are told to stop, nothing further
    is planned. Steps that cannot be cancelled once started are counted in ``not_cancellable`` and finish."""
    try:
        res = await orchestrator.cancel_request(request_id, user_id=user_id)
    except PermissionError as exc:
        raise HTTPException(
            404, "No running plan with that request id"
        ) from exc  # someone else's: same answer as unknown
    if res is None:
        raise HTTPException(404, "No running plan with that request id")
    return RequestCancelResponse(**res.model_dump())


# ============================================================
# HIL (Confirm / Cancel) — for tasks that require human approval
# ============================================================
class ConfirmResponse(BaseModel):
    """Result of POST /tasks/{id}/confirm: the (now running) task plus the grant it created."""

    task: dict[str, Any]
    confirmed: bool = True
    grant: GrantOut | None = None


@router.post("/{task_id}/confirm")
async def confirm_task(
    task_id: str,
    body: GrantRequest | None = Body(default=None),
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Approve a task that is waiting for confirmation.

    Body (all optional; empty = approve this run only)::

        {
            "scope": "once" | "session" | "always",
            "binding": {"mode": "any" | "exact" | "keys", "keys": [...]},
            "days": 90,
            "places": ["1", "3"],
        }

    ``session`` / ``always`` store a grant so the same action does not ask again. The server
    decides what may be remembered (risk and the manifest's ``maxGrantScope``): asking for more
    is a 422. ``places`` answers the one question for everything a script reads (``confirmation.places``): these may be
    read, the others are declined. Nothing here is taken on the client's word except the user's own choice.
    """
    tm = context.orchestrator.task_manager
    try:
        task = await tm.get(task_id)
    except TaskNotFoundError:
        task = None
    if task is None:
        raise HTTPException(404, "Task not found")
    if task.user_id != user_id:
        raise HTTPException(404, "Task not found")
    if task.status != TaskStatus.PAUSED or task.confirmation is None:
        raise HTTPException(
            409,
            detail=ControlErrorBody(
                code="invalid_state", message=f"Task is {task.status.value} and is not waiting for confirmation."
            ).model_dump(),
        )

    req = body or GrantRequest()
    try:
        if req.agent_tools and req.scope != ConsentScope.SESSION:
            raise ConsentError(
                "agent_tools_need_session", "approving an agent's tools together is for this session only"
            )
        if task.confirmation.places and req.scope != ConsentScope.ONCE:
            raise ConsentError("scope_not_allowed", "what a script reads is approved for this run only")
        if req.places is not None and not _may_read(context, task, user_id, req.places):
            await tm.cancel(task_id, reason=CONFIRMATION_DENIED)
            return {"task_id": task_id, "status": "denied", "confirmed": False}
        grant = await context.orchestrator.security_manager.grant_from_confirmation(task, user_id=user_id, request=req)
    except ConsentError as exc:
        raise HTTPException(
            exc.status, detail=ControlErrorBody(code=exc.code, message=exc.message).model_dump()
        ) from exc
    agent_granted: list[str] = []
    if req.agent_tools and grant is not None:
        agent_granted = await context.orchestrator.grant_agent_tools(task, user_id=user_id)
    try:
        task = await tm.resume(task_id)
    except TaskControlError as exc:
        raise HTTPException(409, detail=ControlErrorBody(code=exc.code, message=exc.message).model_dump()) from exc
    return {
        **ConfirmResponse(
            task=_serialize_task(task),
            grant=GrantOut.from_grant(grant) if grant else None,
        ).model_dump(mode="json"),
        # kept for older clients that read these two fields
        "task_id": task_id,
        "status": "confirmed",
        "agent_tools_granted": agent_granted,
    }


@router.post("/{task_id}/deny")
async def deny_task(
    task_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    tm = context.orchestrator.task_manager
    task = await tm.get(task_id)
    if task is None:
        raise HTTPException(404, "Task not found")
    if task.user_id != user_id:
        raise HTTPException(404, "Task not found")
    if task.confirmation is not None and task.confirmation.places:
        tm.reading.answer(task, ())  # the question named them all, so "no" is the answer for all
    await tm.cancel(task_id, reason=CONFIRMATION_DENIED)
    return {"task_id": task_id, "status": "denied"}


def _may_read(context: PAIAppContext, task: Task, user_id: str, places: list[str]) -> bool:
    """Keep which places of its question the user allows. Returns whether the asking step itself may read.

    Raises:
        ConsentError: The question had no places, or not these.
    """
    if task.confirmation is None or not task.confirmation.places:
        raise ConsentError("no_places", "this question is about one action")
    try:
        may_read = bool(context.orchestrator.task_manager.reading.answer(task, places))
    except ValueError as err:
        raise ConsentError("unknown_place", str(err)) from err
    context.orchestrator.security_manager.audit_read_places(task, user_id=user_id, allowed=places)
    return may_read


@router.websocket("/{session_id}/stream")
async def chat_status_stream(websocket: WebSocket, session_id: str) -> None:
    """Live status updates for an in-flight chat request.

    The client opens this once when the chat screen mounts, and keeps
    it open across messages. Each `POST /chat` made while the WS is
    open produces a stream of `chat.status` events on the event bus;
    this route filters them by session_id and forwards the payload.

    Auth: ``Authorization: Bearer`` header, or a single-use ``?ticket=`` from ``POST /auth/stream-ticket``
    (ISS-0442); ``?token=<jwt>`` only while the deprecated ``allow_token_in_url`` is on.

    Ownership: a not-yet-existing session is allowed — the first POST
    creates it under the caller. An existing session owned by another
    user is rejected with 4403.
    """
    # ── 1. Auth ──
    context = websocket.app.state.context
    # Signature, expiry AND revocation: a token from before a password change is refused here too (ISS-0429).
    user_id = await authenticate_stream(context, websocket.headers, websocket.query_params)
    if user_id is None:
        await websocket.close(code=4401)
        return

    event_bus = context.orchestrator.event_bus

    # ── 2. Ownership + availability ──
    access = await check_stream_access(context, session_id, user_id)
    if access == StreamAccess.FORBIDDEN:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "message": "Session belongs to another user",
            }
        )
        await websocket.close(code=4403)
        return

    if access == StreamAccess.UNAVAILABLE:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "message": "Status stream unavailable",
            }
        )
        await websocket.close(code=4511)
        return

    # ── 3. Subscribe (shared with the SSE route) ──
    stream = SessionEventStream(event_bus, session_id, user_id=user_id)
    await stream.__aenter__()

    await websocket.accept()
    await websocket.send_json({"type": "connected", "session_id": session_id})

    # ── 4. Drain queue → WS, detect disconnect ──
    async def _forward() -> None:
        while True:
            item = await stream.next()
            await websocket.send_json(item.ws_payload())

    async def _wait_disconnect() -> None:
        while True:
            try:
                await websocket.receive_text()
            except WebSocketDisconnect:
                return

    try:
        forward_task = asyncio.create_task(_forward())
        disconnect_task = asyncio.create_task(_wait_disconnect())
        waiters = {forward_task, disconnect_task}
        flag = getattr(context, "shutting_down", None)
        if flag is not None:  # server stopping: end the stream, don't wait for the client
            waiters.add(asyncio.create_task(flag.wait()))
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        for t in waiters:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
    except Exception:
        logger.exception("chat status stream error for %s", session_id)
    finally:
        await stream.__aexit__(None, None, None)  # best-effort unsubscribe
        with contextlib.suppress(Exception):
            await websocket.close()


def _shutdown_event(context: Any) -> asyncio.Event | None:
    """The server's shutdown event (set when shutdown begins); streams wake on it at once (ISS-0445)."""
    flag = getattr(context, "shutting_down", None)
    return flag if isinstance(flag, asyncio.Event) else None


# ============================================================
# SSE twin of the status WebSocket (same events, same access rule)
# ============================================================


@router.get("/{session_id}/events")
async def task_events_sse(
    session_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> StreamingResponse:
    """Live ``task.*`` / ``dag.*`` events for a chat session as ``text/event-stream``.

    Auth: ``Authorization: Bearer`` / cookie, or a single-use ``?ticket=`` from ``POST /auth/stream-ticket`` (for
    ``EventSource``, which cannot set headers). The login token is never taken from this URL (ISS-0442).
    """
    access = await check_stream_access(context, session_id, user_id)
    if access == StreamAccess.FORBIDDEN:
        raise HTTPException(403, "Session belongs to another user")
    if access == StreamAccess.UNAVAILABLE:
        raise HTTPException(503, "Status stream unavailable")

    stream = SessionEventStream(context.orchestrator.event_bus, session_id, user_id=user_id)
    await stream.__aenter__()

    async def body() -> AsyncIterator[str]:
        try:
            async for chunk in sse_events(
                stream,
                session_id=session_id,
                is_disconnected=request.is_disconnected,
                stop=_shutdown_event(context),
            ):
                yield chunk
        finally:
            await stream.__aexit__(None, None, None)

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )

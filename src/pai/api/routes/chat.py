"""
Chat endpoint — receives a user goal as text and drives the orchestrator.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from enum import StrEnum
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_user
from pai.api.stream_stop import wait_or_stop
from pai.app_context import PAIAppContext, get_app_context, get_db_session, get_orchestrator
from pai.documents.attachments import MAX_ATTACHMENTS, load_attachments
from pai.documents.uploads import UploadError
from pai.event_bus.events import EventType
from pai.llm.context_window import ContextFull, PromptTooLarge
from pai.llm.limits import UsageLimitExceeded
from pai.memory.compaction import COMPACTION_FRAME_TYPE, ChatContextState
from pai.orchestration import chat_edit
from pai.orchestration.idempotency import IdempotencyKey, IdempotentRunAborted
from pai.orchestration.orchestrator import (
    OrchestrationError,
    TaskOrchestrator,
)
from pai.orchestration.streaming import ReplySink
from pai.planning.dag_models import DagStartedEvent, NodeStatus
from pai.planning.errors import CannotPlanError
from pai.planning.foreach import CHILD_SEPARATOR
from pai.planning.staging import CONTINUE_CAPABILITY_ID
from pai.security.tokens.stream_ticket import authenticate_stream
from pai.storage.models import ChatSessionModel
from pai.storage.repositories.chat import ChatRepository, MessagePlace, RemovedTurns
from pai_bus import Event

router = APIRouter(prefix="/chat", tags=["chat"])

# Total time we allow a synchronous chat request to spend in the orchestrator.
CHAT_TIMEOUT_SECONDS = float(os.getenv("PAI_CHAT_TIMEOUT_SECONDS", "600.0"))


# ------------------------------------------------------------------
# Request / response models
# ------------------------------------------------------------------


class ChatRequest(BaseModel):
    device_id: str = Field(..., description="Source device making the request")
    message: str = Field(..., min_length=1, description="User goal")
    mode: str = Field("text", description="'text' or 'voice'")
    conversation_id: str | None = None
    session_id: str | None = None
    attachments: list[str] = Field(
        default_factory=list,
        max_length=MAX_ATTACHMENTS,
        description="Ids of the user's own uploads (POST /documents/uploads) to read with this message",
    )
    message_id: str | None = Field(
        None,
        pattern=r"^[0-9a-f]{32}$",
        description="Id the client gives this message, so that it can edit it later without asking the server for the id",
    )
    edit_message_id: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The user's earlier message of this chat that this one replaces: it and everything after it are "
        "deleted, and the chat goes on from here",
    )
    suggestion_id: str | None = Field(
        None,
        max_length=64,
        description="Accept this offer (GET /suggestions): its stored text is what runs, whatever `message` says, and "
        "every acting step asks",
    )


class ChatTaskResult(BaseModel):
    task_id: str | None = None
    status: str | None = None
    capability: str | None = None
    device_id: str | None = None
    executor_id: str | None = None
    error: str | None = None
    output: Any = None
    reply: str | None = None


class ConnectOffer(BaseModel):
    """A service the request named that the user could connect; the apps show a button for it under the reply."""

    id: str
    name: str
    reconnect: bool


class ChatResponse(BaseModel):
    message: str
    status: str
    session_id: str
    request_id: str | None = None
    plan_id: str | None = None
    task_id: str | None = None
    tasks: list[ChatTaskResult] = []
    connect: list[ConnectOffer] = []
    # How long the server took to answer, from receiving the request to the final reply, in milliseconds (the apps show
    # it as the request's total time). An Idempotency-Key replay returns the first run's time.
    elapsed_ms: int | None = None


def _elapsed_ms(started: float) -> int:
    """Milliseconds since ``started`` (a ``time.monotonic()`` reading taken when the request arrived)."""
    return int((time.monotonic() - started) * 1000)


# ------------------------------------------------------------------
# Response formatter
# ------------------------------------------------------------------

_TITLE_MAX_CHARS = 60
_STREAM_KEEPALIVE_IDLE_SECONDS = 15.0

CHAT_CAPABILITY = "chat.reply"
CHAT_CAPABILITIES = ("chat.reply", "chat.ask")  # a question to the user is also a reply to show


def _format_chat_message(
    goal: str,
    status: str,
    results: list[dict[str, Any]],
    failed: list[str],
) -> str:
    if status == "completed":
        if not results:
            return f"Done — no tasks were needed for: {goal!r}."

        # ── 1. If any task was a chat.reply, return its text verbatim.
        #    The LLM already wrote what the user should see.
        chat_replies = [r["reply"] for r in results if (r.get("capability") in CHAT_CAPABILITIES) and r.get("reply")]
        if chat_replies:
            return "\n\n".join(chat_replies)

        # ── 2. Otherwise summarise tool results.
        lines = [f"Completed {len(results)} task(s):"]
        for r in results:
            cap = r.get("capability") or r.get("type") or "task"
            dev = r.get("device_id") or "device"
            ok = r.get("status", "completed") == "completed"
            marker = "✓" if ok else "✗"
            lines.append(f"  {marker} {cap} on {dev}")
        return "\n".join(lines)

    # A failed plan still gets the reply the assistant wrote for the user (it explains what went
    # wrong); never replace it with a bare "task failed".
    chat_replies = [r["reply"] for r in results if r.get("capability") in CHAT_CAPABILITIES and r.get("reply")]
    if chat_replies:
        return "\n\n".join(chat_replies)

    # No reply: say, in plain words, what each failed step ran into (computed once, server-side).
    reasons = []
    for r in results:
        msg = r.get("user_message")
        if msg and r.get("status") != "completed":
            hint = r.get("hint")
            reasons.append(f"{msg} {hint}".strip() if hint else msg)
    if reasons:
        return "\n\n".join(dict.fromkeys(reasons))  # de-duplicated, order kept

    if failed:
        return f"I ran into an error. {len(failed)} task(s) failed: {', '.join(failed)}"

    return f"Request finished with status: {status}"


def _extract_tasks(results: list[dict[str, Any]]) -> list[ChatTaskResult]:
    out: list[ChatTaskResult] = []
    for r in results:
        out.append(
            ChatTaskResult(
                task_id=r.get("task_id") or r.get("id"),
                status=r.get("status")
                or (None if r.get("success") is None else "completed" if r.get("success") else "failed"),
                capability=r.get("capability") or r.get("type"),
                device_id=r.get("device_id"),
                executor_id=r.get("executor_id"),
                error=r.get("error"),
                output=r.get("output", r.get("result")),
                reply=r.get("reply"),
            )
        )
    return out


def _title_from_goal(goal: str) -> str:
    g = goal.strip().replace("\n", " ")
    return (g[:_TITLE_MAX_CHARS] + "…") if len(g) > _TITLE_MAX_CHARS else (g or "New chat")


# ------------------------------------------------------------------
# Main chat route
# ------------------------------------------------------------------


@router.post("", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    response: Response,
    user_id: str = Depends(get_current_user),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
    db_session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
) -> ChatResponse:
    """Submit a goal.

    ``Idempotency-Key`` (optional): a retried POST with the same key never runs the goal
    twice. While the first is in flight a duplicate waits for it; afterwards it gets the
    stored response (``Idempotent-Replay: true``). Scoped per user and session.
    """
    started = time.monotonic()
    try:
        key = IdempotencyKey.from_header(idempotency_key, user_id=user_id, session_id=request.session_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        async with orchestrator.idempotency.guard(key) as guard:
            if guard.is_replay:
                response.headers["Idempotent-Replay"] = "true"
                return guard.replay
            result = await _run_chat(
                request,
                user_id,
                orchestrator,
                db_session,
                uploads=_uploads_of(orchestrator),
                request_id=key.request_id if key else None,
            )
            result.elapsed_ms = _elapsed_ms(started)
            # A failed outcome is only briefly cached so the client can retry soon.
            guard.set_result(result, success=result.status == "completed")
            return result
    except IdempotentRunAborted as exc:
        raise HTTPException(
            status_code=409,
            detail="The original request with this Idempotency-Key was interrupted; retry.",
        ) from exc


def _uploads_of(orchestrator: Any) -> Any:
    return getattr(getattr(orchestrator, "documents", None), "uploads", None)


async def _connect_offers(orchestrator: TaskOrchestrator, user_id: str, message: str) -> list[ConnectOffer]:
    """What the user could connect to make this request work better (PAI-PLG-019). Never fails a finished reply."""
    services = getattr(getattr(orchestrator, "capability_router", None), "services", None)
    if services is None or orchestrator.command_registry.is_command(message):
        return []
    try:
        missing = await services.named_but_missing(user_id, message)
    except SQLAlchemyError as exc:
        logger.warning("chat: cannot tell which services are connected: {}", exc)
        return []
    return [ConnectOffer(id=s.id, name=s.name, reconnect=s.reconnect) for s in missing]


async def _run_chat(
    request: ChatRequest,
    user_id: str,
    orchestrator: TaskOrchestrator,
    db_session: AsyncSession,
    *,
    uploads: Any = None,
    request_id: str | None,
    reply_sink: ReplySink | None = None,
) -> ChatResponse:
    """One chat turn, then the background fold of older turns into the running summary (PAI-MEM-008).

    The fold is asked for on EVERY stored turn, the early answers (slash commands, usage limit, failures) included:
    those messages count toward the chat's length too. It is a no-op while the feature is off or nothing is pending."""
    response = await _run_chat_turn(
        request, user_id, orchestrator, db_session, uploads=uploads, request_id=request_id, reply_sink=reply_sink
    )
    response.connect = await _connect_offers(orchestrator, user_id, request.message)
    summarizer = getattr(orchestrator, "session_summarizer", None)
    if summarizer is not None and response.session_id:
        summarizer.maybe_schedule(user_id, response.session_id)
    return response


async def _is_stored(repo: ChatRepository, request: ChatRequest, session_id: str, user_id: str) -> bool:
    """Whether this very message was stored by an earlier try (a client that lost its connection sends it again)."""
    if request.message_id is None:
        return False
    place = await repo.message_place(request.message_id)
    if place is None:
        return False
    if place != MessagePlace(session_id=session_id, user_id=user_id, role="user"):
        raise HTTPException(status_code=409, detail="This message id is already used")
    return True


async def _remove_edited(
    repo: ChatRepository, request: ChatRequest, session_id: str, user_id: str, orchestrator: TaskOrchestrator
) -> RemovedTurns:
    """Take the edited message and everything after it out of the chat; the caller commits."""
    if not await chat_edit.wait_until_idle(orchestrator, user_id, session_id):
        raise HTTPException(status_code=409, detail="PAI is still working in this chat. Stop it, then edit the message.")
    removed = await repo.remove_from(session_id, request.edit_message_id or "", user_id=user_id)
    if removed is None:
        raise HTTPException(status_code=404, detail="The message to edit is no longer in this chat")
    return removed


async def _run_chat_turn(
    request: ChatRequest,
    user_id: str,
    orchestrator: TaskOrchestrator,
    db_session: AsyncSession,
    *,
    uploads: Any = None,
    request_id: str | None,
    reply_sink: ReplySink | None = None,
) -> ChatResponse:
    logger.info(
        "chat: user={} device={} goal={!r}",
        user_id,
        request.device_id,
        request.message,
    )
    repo = ChatRepository(db_session)
    session_id = await repo.usable_session_id(request.session_id)

    # 0. Attached files (the user's own uploads): resolved BEFORE anything is stored, so a bad id is a plain error.
    try:
        attachments = await load_attachments(uploads, user_id, request.attachments)
    except UploadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None

    # 0a. The claimed source device must be the caller's own (ISS-0189): it feeds the remote-access rule.
    dm = getattr(orchestrator, "device_manager", None)
    if dm is not None:
        device = await dm.get(request.device_id)
        if device is None or getattr(device, "user_id", None) != user_id:
            raise HTTPException(status_code=404, detail="Device not found")

    # 0a'. An accepted offer (PAI-AGT-008): the text comes from the server, and one offer runs once.
    if request.suggestion_id:
        suggestions = getattr(orchestrator, "suggestions", None)
        text = None
        if suggestions is not None and suggestions.enabled:
            text = await suggestions.accept(user_id, request.suggestion_id, request_id or "")
        if text is None:
            raise HTTPException(status_code=409, detail="This offer is no longer open")
        request = request.model_copy(update={"message": text, "edit_message_id": None, "attachments": []})
        attachments = []

    # 0b. An edited message: it and everything after it go, in the transaction that stores the new text (ISS-0507).
    resent = await _is_stored(repo, request, session_id, user_id)
    removed = None
    if request.edit_message_id and not resent:
        removed = await _remove_edited(repo, request, session_id, user_id, orchestrator)

    # 1. Ensure session exists + persist the user turn
    try:
        await repo.get_or_create_session(
            user_id,
            session_id,
            title=_title_from_goal(request.message),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Session not owned by user") from exc

    if removed is not None and removed.messages_left == 0:
        await repo.retitle(session_id, user_id, _title_from_goal(removed.text), _title_from_goal(request.message))
    if not resent:
        about: dict[str, Any] = {"attachments": [a.public() for a in attachments]} if attachments else {}
        if request_id:  # which turns to forget when this message is edited, also when its reply was never stored
            about["request_id"] = request_id
        await repo.append_message(session_id, "user", request.message, metadata=about, message_id=request.message_id)
    await db_session.commit()
    if removed is not None:
        await chat_edit.forget_removed(orchestrator, user_id, session_id, removed.request_ids)

    # 1b. Over the account's usage limit: say so plainly instead of failing a plan. Slash commands call no
    # model, so they still run (/usage shows why); one that starts a full request (/run) is refused like any other.
    guard = getattr(orchestrator, "usage_guard", None)
    if guard is not None and (
        not orchestrator.command_registry.is_command(request.message)
        or orchestrator.command_registry.acts(request.message)
    ):
        try:
            await guard.check(user_id)
        except UsageLimitExceeded as exc:
            message = str(exc)
            await repo.append_message(
                session_id, "assistant", message, status="failed", metadata={"error": "usage_limit_exceeded"}
            )
            await db_session.commit()
            return ChatResponse(
                message=message, status="failed", session_id=session_id, request_id=request_id, tasks=[]
            )

    # 2. Run orchestrator (unchanged), but always pass the concrete session_id
    try:
        result = await asyncio.wait_for(
            orchestrator.run(
                user_id=user_id,
                goal=request.message,
                session_id=session_id,
                source_device_id=request.device_id,
                request_id=request_id,
                reply_sink=reply_sink,
                context={
                    "mode": request.mode,
                    "device_id": request.device_id,
                    **({"suggestion_id": request.suggestion_id} if request.suggestion_id else {}),
                    **(
                        {
                            "attachments": [
                                {"id": a.id, "name": a.name, "text": a.text, "truncated": a.truncated}
                                for a in attachments
                            ]
                        }
                        if attachments
                        else {}
                    ),
                },
            ),
            timeout=CHAT_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        logger.error(
            "chat: orchestration timed out after {}s for goal={!r}",
            CHAT_TIMEOUT_SECONDS,
            request.message,
        )
        message = f"Execution exceeded {CHAT_TIMEOUT_SECONDS:.0f}s."
        await repo.append_message(
            session_id,
            "assistant",
            message,
            status="failed",
            metadata={"error": "timeout"},
        )

        await db_session.commit()
        return ChatResponse(
            message=message,
            status="failed",
            session_id=session_id,
            tasks=[],
        )

    except UsageLimitExceeded as exc:  # the limit was reached while the request was running
        message = str(exc)
        await repo.append_message(
            session_id, "assistant", message, status="failed", metadata={"error": "usage_limit_exceeded"}
        )
        await db_session.commit()
        return ChatResponse(message=message, status="failed", session_id=session_id, tasks=[])
    except OrchestrationError as exc:
        logger.error("chat: orchestration error: {}", exc)
        message = f"Orchestration error: {exc}"
        await repo.append_message(
            session_id,
            "assistant",
            message,
            status="failed",
            metadata={"error": str(exc)},
        )
        await db_session.commit()
        return ChatResponse(
            message=message,
            status="failed",
            session_id=session_id,
            tasks=[],
        )
    except (PromptTooLarge, ContextFull) as exc:
        logger.warning("chat: {}", exc)  # expected condition (window too small), not a bug: no traceback
        message = f"This request is too big for the model's context window: {exc}"
        await repo.append_message(
            session_id,
            "assistant",
            message,
            status="failed",
            metadata={"error": "context_window"},
        )
        await db_session.commit()
        return ChatResponse(
            message=message,
            status="failed",
            session_id=session_id,
            tasks=[],
        )
    except CannotPlanError as exc:  # expected condition, already worded for the user: no traceback
        message = str(exc)
        logger.info("chat: this request cannot be planned ({}): {}", exc.code, message)
        await repo.append_message(
            session_id, "assistant", message, status="failed", metadata={"error": exc.code}
        )
        await db_session.commit()
        return ChatResponse(message=message, status="failed", session_id=session_id, tasks=[])
    except Exception as exc:  # noqa: BLE001 - any orchestrator failure is logged and returned as a failed chat message
        logger.exception("chat: unexpected failure: {}", exc)
        message = f"Orchestrator failed: {exc}"
        await repo.append_message(
            session_id,
            "assistant",
            message,
            status="failed",
            metadata={"error": str(exc)},
        )
        await db_session.commit()
        return ChatResponse(
            message=message,
            status="failed",
            session_id=session_id,
            tasks=[],
        )
    # --------------------------------------------------------------
    # Format result
    # --------------------------------------------------------------

    # 3. Format + persist assistant turn
    status = result.get("status", "unknown")
    if status == "superseded":
        # A newer message of this session replaced this one while it was still being planned: that run answers for
        # both. No assistant turn is stored for this one.
        return ChatResponse(
            message="", status="superseded", session_id=session_id, request_id=result.get("request_id"), tasks=[]
        )
    results_raw = list(result.get("results") or [])
    failed = list(result.get("failed") or [])
    tasks = _extract_tasks(results_raw)
    primary_task_id = tasks[0].task_id if tasks else None
    if results_raw and str(results_raw[0].get("capability") or "").startswith("command.") and result.get("message"):
        message = str(result["message"])  # a slash command wrote its own reply: show it as is
    else:
        message = _format_chat_message(
            goal=request.message,
            status=status,
            results=results_raw,
            failed=failed,
        )

    await repo.append_message(
        session_id,
        "assistant",
        message,
        plan_id=result.get("plan_id"),
        task_id=primary_task_id,
        status=status,
        # request_id: which trace, attempts and events belong to this message (needed when the chat is deleted)
        metadata={"tasks": [t.model_dump() for t in tasks], "request_id": result.get("request_id")},
    )
    await db_session.commit()

    return ChatResponse(
        message=message,
        status=status,
        session_id=session_id,  # <-- client stores this
        request_id=result.get("request_id"),
        plan_id=result.get("plan_id"),
        task_id=primary_task_id,
        tasks=tasks,
    )


# ============================================================
# Streaming chat (SSE) — the reply arrives token-by-token
# ============================================================


class _SseHub:
    """Collects everything one streamed chat request produces, in order.

    Implements ReplySink (lossless deltas from the orchestrator) and also receives the
    request's ``chat.status`` bus events. The SSE body just drains ``queue``.
    """

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def on_delta(self, text: str) -> None:
        if text:
            self.queue.put_nowait(("delta", {"delta": text}))

    async def on_done(self, text: str) -> None:  # the final text rides in the `done` event
        return None

    def put(self, event: str, data: dict[str, Any]) -> None:
        self.queue.put_nowait((event, data))

    def close(self) -> None:
        self.queue.put_nowait(None)


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


#: What a client is told about a skill run (the bus event also carries the user and session it belongs to).
_SKILL_FRAME_FIELDS = ("run_id", "skill_id", "name", "steps", "step", "title", "status", "note", "question", "can_change")


class ChatStreamEvent(StrEnum):
    """SSE event names of ``POST /chat/stream`` that carry the plan card (the wire values the clients read)."""

    PLAN = "plan"
    STEP = "step"
    SKILL_RUN = "skill.run"  # a skill run started: its steps
    SKILL_STEP = "skill.step"  # one of them changed
    SKILL_WAITING = "skill.waiting"  # it stopped at a checkpoint: the question to the user
    APPROVAL_GROUP = "approval_group"  # one question for several steps: open, or not any more


class StreamPlanStep(BaseModel):
    """One step of a plan as the chat's plan card shows it."""

    task_id: str
    capability: str | None = None
    title: str
    device_id: str | None = None
    device_name: str | None = None
    depends_on: list[str] = Field(default_factory=list)


class StreamPlanFrame(BaseModel):
    """``plan``: the steps a plan (a first plan, a later stage or a replacement) is about to run. The client merges
    the frames of one request by ``task_id``."""

    steps: list[StreamPlanStep]
    stage: int | None = None


class StreamStepFrame(BaseModel):
    """``step``: a step started (``state`` running) or finished (its status, ``duration_ms`` when it ran here)."""

    task_id: str
    capability: str | None = None
    state: str
    error: str | None = None
    title: str | None = None
    device_id: str | None = None
    device_name: str | None = None
    duration_ms: int | None = None
    elapsed_ms: int | None = None  # since the request arrived: the apps time each stage line with it
    summary: str | None = None  # a finished step's result in a few words ("12 entries"), from its shape, never its text


_STEP_ERROR_MAX_CHARS = 300
_STEP_SUMMARY_MAX_CHARS = 60  # step_summary.MAX_SUMMARY_CHARS: the event is re-checked, not trusted


def _is_internal_step(capability: str | None) -> bool:
    """A step the user never sees as a step: the reply / question (``chat.*``) and the staging marker. The same
    steps the outcome check leaves out (``outcome_check.is_tool_entry``)."""
    return bool(capability) and (str(capability).startswith("chat.") or capability == CONTINUE_CAPABILITY_ID)


async def _device_names(orchestrator: Any, user_id: str) -> dict[str, str]:
    """id -> name of the caller's OWN devices, read once per stream: the bus awaits every handler in turn, so a
    step handler must not wait on the registry or the database. Empty when the devices cannot be listed (the
    names are a convenience; a step simply shows no device)."""
    dm = getattr(orchestrator, "device_manager", None)
    if dm is None:
        return {}
    try:
        devices = await dm.list_devices(user_id)
    except SQLAlchemyError as exc:  # the registry reloads from the database: names are optional, the stream starts
        logger.warning("chat stream: could not list the devices of {}: {}", user_id, exc)
        return {}
    return {d.id: d.name for d in devices if getattr(d, "user_id", None) == user_id and d.name}


@router.post("/stream")
async def chat_stream(
    body: ChatRequest,
    http_request: Request,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
) -> StreamingResponse:
    """Submit a goal and receive the reply as Server-Sent Events.

    Timing: ``status`` and ``step`` frames carry ``elapsed_ms`` (since the request arrived; a stage line lasts until
    the next frame) and ``done`` carries the total as ``elapsed_ms``.

    Events: ``status`` {stage, message, elapsed_ms} while planning/running tools; ``plan`` {steps: [{task_id, capability,
    title, device_id, device_name, depends_on}], stage} when a plan, a later stage or a replacement plan is about to
    run (``chat.*`` and ``plan.continue`` steps are left out); ``step`` {task_id, capability, state, error, title,
    device_id, device_name, duration_ms, elapsed_ms} as each plan task starts/finishes;
    ``confirm`` {task_id, capability, reason, confirmation} when a step
    needs the user's approval (the page answers with ``POST /tasks/{id}/confirm`` or ``/deny``), then ``confirm_done`` {task_id, outcome} when it was
    answered on any device (the page closes its dialog); ``skill.run`` {run_id, skill_id, name, steps: [{step, title,
    status}]} when a skill starts and ``skill.step`` {run_id, step, title, status, note} as its steps change and
    ``skill.waiting`` {run_id, step, question} when it stops at a checkpoint; ``delta`` {delta}
    for each piece of the reply (already sanitized); ``done`` — the same JSON as
    ``POST /chat``'s ChatResponse; ``error`` {message}. Closing the connection stops the
    request (the user pressed stop).
    """
    orchestrator = context.orchestrator
    try:
        key = IdempotencyKey.from_header(idempotency_key, user_id=user_id, session_id=body.session_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    request_id = key.request_id if key else uuid.uuid4().hex
    hub = _SseHub()
    request_started = time.monotonic()  # every status/step frame and the final `done` carry the time since this moment

    async def _on_status(event: Event) -> None:
        if event.data.get("request_id") == request_id:
            hub.put(
                "status",
                {
                    "stage": event.data.get("stage"),
                    "message": event.data.get("message", ""),
                    "elapsed_ms": _elapsed_ms(request_started),
                },
            )

    async def _run() -> None:
        try:
            # Own DB session: a Depends(get_db_session) session would be closed before the
            # streaming body finishes.
            # Same Idempotency-Key => never run twice. A duplicate waits for the first run and
            # then gets just the final `done` event (the deltas were already delivered once).
            async with orchestrator.idempotency.guard(key) as guard:
                if guard.is_replay:
                    result = guard.replay
                else:
                    async with context.database.session() as db:
                        result = await _run_chat(
                            body,
                            user_id,
                            orchestrator,
                            db,
                            uploads=_uploads_of(orchestrator),
                            request_id=request_id,
                            reply_sink=hub,
                        )
                        result.elapsed_ms = _elapsed_ms(request_started)
                    guard.set_result(result, success=result.status == "completed")
            hub.put("done", result.model_dump(mode="json"))
        except HTTPException as exc:
            hub.put("error", {"message": str(exc.detail), "status": exc.status_code})
        except IdempotentRunAborted:
            hub.put(
                "error",
                {"message": "The original request with this Idempotency-Key was interrupted; retry.", "status": 409},
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - failure is logged and sent as an error event
            logger.exception("chat stream failed: {}", exc)
            hub.put("error", {"message": f"Orchestrator failed: {exc}"})
        finally:
            hub.close()

    def _device_name(device_id: str | None) -> str | None:
        return device_names.get(device_id) if device_id else None

    async def _on_plan(event: Event) -> None:
        if event.data.get("request_id") != request_id:
            return
        try:
            dag = DagStartedEvent.model_validate(event.data)
        except ValidationError as exc:
            logger.warning("chat stream: malformed dag.started for {}: {}", request_id, exc)
            return
        steps = [
            StreamPlanStep(
                task_id=s.task_id,
                capability=s.capability,
                title=s.title,
                device_id=s.device_id,
                device_name=_device_name(s.device_id),
                depends_on=s.depends_on,
            )
            for s in dag.steps
            if not _is_internal_step(s.capability)
        ]
        if dag.goes_on:  # most of them are steps the user has seen already: the others are listed as they start
            return
        listed.update(step.task_id for step in steps)
        if steps:
            hub.put(ChatStreamEvent.PLAN, StreamPlanFrame(steps=steps, stage=dag.stage).model_dump(mode="json"))

    async def _on_step(event: Event) -> None:
        d = event.data
        if d.get("request_id") != request_id or _is_internal_step(d.get("capability")):
            return
        # Read field by field (not validated as a DagTask*Event): a frame missing a routing field still reaches the
        # page, as it always has.
        started = str(getattr(event, "event_type", "")).endswith("task_started")
        # A step in a loop is one line, however many rounds it has: a round that starts means the step runs, and the
        # step's own end says how they went.
        task_id, _, is_round = str(d.get("task_id") or "").partition(CHILD_SEPARATOR)
        if is_round and (not started or task_id in running):
            return
        if not started and task_id not in listed and (d.get("reused") or d.get("status") == NodeStatus.NOT_NEEDED):
            return  # of a script that was written again: nothing ran
        listed.add(task_id)
        running.add(task_id)
        error, device_id, duration_ms = d.get("error"), d.get("device_id"), d.get("duration_ms")
        summary = d.get("summary")
        hub.put(
            ChatStreamEvent.STEP,
            StreamStepFrame(
                task_id=task_id,
                capability=d.get("capability"),
                state="running" if started else str(d.get("status") or "completed"),
                error=str(error)[:_STEP_ERROR_MAX_CHARS] if error else None,
                title=d.get("title"),
                device_id=device_id,
                device_name=_device_name(device_id),
                duration_ms=duration_ms if isinstance(duration_ms, int) and not started else None,
                elapsed_ms=_elapsed_ms(request_started),
                summary=summary[:_STEP_SUMMARY_MAX_CHARS] if isinstance(summary, str) and not started else None,
            ).model_dump(mode="json"),
        )

    async def _on_skill(event: Event) -> None:
        d = event.data
        if d.get("request_id") != request_id:
            return
        name = ChatStreamEvent(str(getattr(event.event_type, "value", event.event_type)))
        frame = {k: d[k] for k in _SKILL_FRAME_FIELDS if k in d}
        hub.put(name, {**frame, "elapsed_ms": _elapsed_ms(request_started)})

    async def _on_confirm(event: Event) -> None:
        """A step of THIS chat needs the user's approval: the web page shows its own dialog (the same choice the
        app offers). Only the server-built, secret-masked `confirmation` goes out, never the raw parameters."""
        d = event.data
        if d.get("user_id") != user_id or not body.session_id or d.get("session_id") != body.session_id:
            return
        by = d.get("requested_by_device")  # asked for by another of the user's devices: that one answers
        if by and body.device_id and by != body.device_id:
            return
        hub.put(
            "confirm",
            {
                "task_id": d.get("task_id"),
                "capability": d.get("capability"),
                "reason": d.get("reason") or "",
                "confirmation": d.get("confirmation"),
            },
        )

    async def _on_confirm_done(event: Event) -> None:
        d = event.data
        if d.get("user_id") != user_id or not body.session_id or d.get("session_id") != body.session_id:
            return
        hub.put("confirm_done", {"task_id": d.get("task_id"), "outcome": d.get("outcome")})

    async def _on_approval_group(event: Event) -> None:
        """Several steps of THIS chat wait: the page shows one question for them, or closes it."""
        d = event.data
        if d.get("user_id") != user_id or not body.session_id or d.get("session_id") != body.session_id:
            return
        by = d.get("requested_by_device")
        if by and body.device_id and by != body.device_id:
            return
        hub.put(ChatStreamEvent.APPROVAL_GROUP, {"id": d.get("id"), "status": d.get("status"), "items": d.get("items")})

    listed: set[str] = set()  # the steps the page shows
    running: set[str] = set()  # those that started, or ended
    device_names = await _device_names(orchestrator, user_id)
    sub_id = await orchestrator.event_bus.subscribe("chat.status", _on_status)
    step_ids = [await orchestrator.event_bus.subscribe(EventType.DAG_STARTED.value, _on_plan)]
    step_ids += [await orchestrator.event_bus.subscribe(t, _on_step) for t in ("dag.task_started", "dag.task_finished")]
    skill_events = (EventType.SKILL_RUN, EventType.SKILL_STEP, EventType.SKILL_WAITING)
    step_ids += [await orchestrator.event_bus.subscribe(t, _on_skill) for t in skill_events]
    step_ids.append(await orchestrator.event_bus.subscribe("task.confirmation_requested", _on_confirm))
    step_ids.append(await orchestrator.event_bus.subscribe("task.confirmation_resolved", _on_confirm_done))
    step_ids.append(await orchestrator.event_bus.subscribe(EventType.APPROVAL_GROUP, _on_approval_group))
    runner = asyncio.create_task(_run(), name=f"chat_stream:{request_id}")

    async def _body() -> AsyncIterator[str]:
        try:
            yield "retry: 3000\n\n"
            idle = 0.0
            flag = getattr(context, "shutting_down", None)
            stop = flag if isinstance(flag, asyncio.Event) else None

            async def _next_boxed() -> tuple[Any]:
                return (await hub.queue.get(),)  # boxed: a None item is the end-of-stream marker

            while True:
                if stop is not None and stop.is_set():
                    return  # server stopping: finally-block cancels the run
                # The shutdown event wakes this wait at once, so an idle stream does not outlive it (ISS-0445).
                boxed = await wait_or_stop(_next_boxed(), timeout=1.0, stop=stop)
                if boxed is None:
                    if stop is not None and stop.is_set():
                        return
                    if await http_request.is_disconnected():
                        return
                    idle += 1.0
                    if idle >= _STREAM_KEEPALIVE_IDLE_SECONDS:
                        idle = 0.0
                        yield ": keep-alive\n\n"
                    continue
                item = boxed[0]
                idle = 0.0
                if item is None:
                    return
                yield _sse(*item)
        finally:
            # Client gone or finished: stop the run (cancels the LLM stream and tasks).
            if not runner.done():
                runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
            with contextlib.suppress(Exception):
                await orchestrator.event_bus.unsubscribe(sub_id)
                for sid in step_ids:
                    await orchestrator.event_bus.unsubscribe(sid)

    return StreamingResponse(
        _body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Request-Id": request_id},
    )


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
    # Signature, expiry AND revocation (password changed or account deleted since: F-SEC-A7, ISS-0429).
    user_id = await authenticate_stream(websocket.app.state.context, websocket.headers, websocket.query_params)
    if user_id is None:
        await websocket.close(code=4401)
        return

    context = websocket.app.state.context
    event_bus = context.orchestrator.event_bus

    # ── 2. Ownership check ──
    async with context.database.session() as db:
        result = await db.execute(
            select(ChatSessionModel).where(
                ChatSessionModel.id == session_id,
            )
        )
        existing = result.scalar_one_or_none()

    if existing is not None and existing.user_id != user_id:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "message": "Session belongs to another user",
            }
        )
        await websocket.close(code=4403)
        return

    if event_bus is None:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "message": "Status stream unavailable",
            }
        )
        await websocket.close(code=4511)
        return

    # ── 3. Subscribe with a fast, non-blocking handler ──
    #
    # The EventBus dispatcher awaits each handler and doesn't isolate
    # slow ones — a handler that does `await websocket.send_json(...)`
    # would block dispatch for *all* subscribers, including other
    # sessions. So the handler just pushes to a local queue, and a
    # separate task drains that queue into the WS.
    local_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)

    async def _on_status(event: Event) -> None:
        if event.data.get("session_id") != session_id:
            return
        # Additive tag so clients can tell status updates from reply deltas
        # (`chat.delta` {seq, delta}, `chat.reply_done` {text}). Best-effort: the bus may
        # drop under load — use POST /chat/stream for a lossless reply stream.
        name = getattr(event.event_type, "value", event.event_type)
        payload = {**event.data, "event": name}
        try:
            local_queue.put_nowait(payload)
        except asyncio.QueueFull:
            # Drop oldest, retry once — same policy as the bus itself.
            try:
                local_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                local_queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def _on_compaction(event: Event) -> None:
        # Summary fold status (PAI-MEM-008 "UI status"): only this user's own session, counts only, never text.
        d = event.data
        if d.get("session_id") != session_id or d.get("user_id") != user_id:
            return
        with contextlib.suppress(asyncio.QueueFull):
            local_queue.put_nowait({"event": COMPACTION_FRAME_TYPE, "compaction": d.get("compaction")})

    subscription_ids = [
        await event_bus.subscribe(pattern, _on_status) for pattern in ("chat.status", "chat.delta", "chat.reply_done")
    ]
    subscription_ids.append(await event_bus.subscribe(COMPACTION_FRAME_TYPE, _on_compaction))

    await websocket.accept()
    await websocket.send_json({"type": "connected", "session_id": session_id})

    # ── 4. Drain queue → WS, detect disconnect ──
    async def _forward() -> None:
        while True:
            data = await local_queue.get()
            await websocket.send_json(data)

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
    except Exception:  # noqa: BLE001 - stream error is logged; cleanup follows
        logger.exception("chat status stream error for %s", session_id)
    finally:
        # Best-effort unsubscribe. If the bus has been shut down under
        # us, the call is a no-op.
        for sub_id in subscription_ids:
            with contextlib.suppress(Exception):
                await event_bus.unsubscribe(sub_id)
        with contextlib.suppress(Exception):
            await websocket.close()


class ChatSessionSummary(BaseModel):
    id: str
    title: str
    message_count: int
    last_message_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    # The newest message as one plain line (the sessions list only; null elsewhere or for an empty chat).
    preview: str | None = None


class ChatMessageOut(BaseModel):
    id: str
    role: str
    content: str
    created_at: datetime
    plan_id: str | None = None
    task_id: str | None = None
    status: str | None = None
    tasks: list[ChatTaskResult] = []
    attachments: list[dict[str, Any]] = []  # {id, name, truncated, size} of files attached to a user message


class ChatSearchHit(BaseModel):
    session: ChatSessionSummary
    title_match: bool
    matches: int = Field(description="Messages in this conversation that contain the text")
    snippet: str | None = None
    message_id: str | None = None
    role: str | None = None


class ChatSessionDetail(BaseModel):
    session: ChatSessionSummary
    messages: list[ChatMessageOut]
    # How much of the chat the model reads word for word and how much as a summary (PAI-MEM-008 UI status); null when
    # the server has no summarizer. Counts and times only, never the summary text.
    context: ChatContextState | None = None


class RenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)


def _session_summary(s: ChatSessionModel, preview: str | None = None) -> ChatSessionSummary:
    return ChatSessionSummary(
        id=s.id,
        title=s.title,
        message_count=s.message_count or 0,
        last_message_at=s.last_message_at,
        created_at=s.created_at,
        updated_at=s.updated_at,
        preview=preview,
    )


_PREVIEW_MAX_CHARS = 100


def _preview(text: str) -> str | None:
    """The first non-empty line of ``text``, whitespace collapsed, at most ``_PREVIEW_MAX_CHARS`` (cut after a whole
    word, ending in "…"). None when there is no text."""
    line = next((" ".join(ln.split()) for ln in text.splitlines() if ln.strip()), "")
    if not line:
        return None
    if len(line) <= _PREVIEW_MAX_CHARS:
        return line
    cut = line[: _PREVIEW_MAX_CHARS - 1]
    if line[_PREVIEW_MAX_CHARS - 1] != " " and " " in cut:
        cut = cut.rsplit(" ", 1)[0]  # never end on half a word (a single huge word is cut where it must be)
    return cut.rstrip() + "…"


@router.get("/commands")
async def list_commands(
    context: PAIAppContext = Depends(get_app_context), user_id: str = Depends(get_current_user)
) -> dict[str, Any]:
    """Slash commands for the clients' "/" menu (the orchestrator's registry: one system for all of them)."""
    return {
        "commands": [
            {"name": c.name, "usage": c.usage or f"/{c.name}", "summary": c.description}
            for c in context.orchestrator.command_registry.list_commands()
        ]
    }


@router.get("/search", response_model=list[ChatSearchHit])
async def search_chats(
    q: str = Query(..., min_length=1, max_length=200, description="Text to find in titles and messages"),
    limit: int = Query(30, ge=1, le=100),
    user_id: str = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[ChatSearchHit]:
    """Search your own conversations (title and message text) across every session."""
    if not q.strip():
        raise HTTPException(status_code=422, detail="Type something to search for")
    hits = await ChatRepository(db_session).search(user_id, q, limit=limit)
    return [
        ChatSearchHit(
            session=_session_summary(h["session"]),
            title_match=h["title_match"],
            matches=h["matches"],
            snippet=h["snippet"],
            message_id=h["message_id"],
            role=h["role"],
        )
        for h in hits
    ]


@router.get("/sessions", response_model=list[ChatSessionSummary])
async def list_sessions(
    limit: int = 50,
    offset: int = 0,
    user_id: str = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[ChatSessionSummary]:
    repo = ChatRepository(db_session)
    rows = await repo.list_sessions(user_id, limit=limit, offset=offset)
    heads = await repo.last_message_heads(user_id, [r.id for r in rows])
    return [_session_summary(r, _preview(heads[r.id]) if r.id in heads else None) for r in rows]


@router.get("/sessions/{session_id}", response_model=ChatSessionDetail)
async def get_session(
    session_id: str,
    user_id: str = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    orchestrator: TaskOrchestrator = Depends(get_orchestrator),
) -> ChatSessionDetail:
    repo = ChatRepository(db_session)
    session = await repo.get_session_with_messages(session_id, user_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    messages = [
        ChatMessageOut(
            id=m.id,
            role=m.role,
            content=m.content,
            created_at=m.created_at,
            plan_id=m.plan_id,
            task_id=m.task_id,
            status=m.status,
            tasks=[ChatTaskResult(**t) for t in (m.metadata_json or {}).get("tasks", [])],
            # `size` is null for a message stored before attachments recorded it
            attachments=[
                {"size": None, **a} for a in (m.metadata_json or {}).get("attachments", []) if isinstance(a, dict)
            ],
        )
        for m in session.messages
    ]
    summarizer = getattr(orchestrator, "session_summarizer", None)
    context = await summarizer.state_for(user_id, session_id) if summarizer is not None else None
    return ChatSessionDetail(session=_session_summary(session), messages=messages, context=context)


@router.patch("/sessions/{session_id}", response_model=ChatSessionSummary)
async def rename_session(
    session_id: str,
    body: RenameRequest,
    user_id: str = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> ChatSessionSummary:
    repo = ChatRepository(db_session)
    ok = await repo.rename_session(session_id, user_id, body.title)
    if not ok:
        raise HTTPException(status_code=404, detail="Session not found")
    await db_session.commit()
    # re-fetch to return the canonical summary
    session = await repo.get_session_with_messages(session_id, user_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return _session_summary(session)


@router.delete("/sessions/{session_id}", status_code=204, response_model=None)
async def delete_session(
    session_id: str,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> None:
    """Delete a chat and everything PAI kept because of it, what it learned included (``pai.chat_deletion``)."""
    if not await context.chat_deletion.delete(user_id, session_id):
        raise HTTPException(status_code=404, detail="Session not found")

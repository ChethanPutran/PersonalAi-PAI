"""Admin API: /api/v1/admin/* — run & test things, watch DAGs live, kill tasks.

Everything here is admin-only (``get_current_admin`` re-checks ``is_admin`` against the DB on
every request) and every mutating action is written to the audit log with the admin's id.
"""

from __future__ import annotations

import asyncio
import io
import wave
from collections.abc import AsyncIterator
from typing import Any, Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel

from pai.api.admin.events import AdminEventStream, admin_sse
from pai.api.admin.models import (
    AdminTask,
    CapabilityList,
    DagListResponse,
    DemoKind,
    ErrorDetail,
    LlmRunRequest,
    LlmTestRequest,
    NodeKillResponse,
    OverviewResponse,
    RunAccepted,
    RunDagRequest,
    RunGoalRequest,
    SttResponse,
    TaskActionResponse,
    TaskPage,
    TtsRequest,
    VoiceStatus,
)
from pai.api.admin.service import AdminError, AdminService
from pai.api.dependencies import get_current_admin
from pai.app_context import PAIAppContext, get_app_context
from pai.common.enums.llm import LLMModel, LLMProviderName, LLMRouteName
from pai.llm.cost import current_user
from pai.llm.models import LLMMessage, LLMRequest
from pai.llm.provider import wire_capture
from pai.planning.dag_models import CancelOutcome, DagSnapshot, KillRunResult
from pai.tasks.lifecycle import InvalidTaskTransition
from pai.tasks.store import TaskNotFoundError
from pai.voice.audio import resample
from pai_providers import ProbeRateLimitedError, ProbeResult

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(get_current_admin)])

MAX_TTS_SECONDS = 60.0
STT_TARGET_RATE = 16000
_PCM16_SAMPLE_WIDTH_BYTES = 2
_STEREO_CHANNELS = 2


def get_admin_service(context: PAIAppContext = Depends(get_app_context)) -> AdminService:
    svc = getattr(context, "admin", None)
    if svc is None:
        raise HTTPException(503, detail=ErrorDetail(message="admin panel is disabled").model_dump())
    return svc


def _fail(exc: AdminError) -> HTTPException:
    return HTTPException(exc.status, detail=ErrorDetail(message=exc.message, issues=exc.issues).model_dump())


# ------------------------------------------------------------------ overview


@router.get("/overview", response_model=OverviewResponse)
async def overview(svc: AdminService = Depends(get_admin_service)) -> OverviewResponse:
    return await svc.overview()


@router.get("/capabilities", response_model=CapabilityList)
async def capabilities(
    admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> CapabilityList:
    return await svc.capabilities(admin_id)


# --------------------------------------------------------------------- tasks


@router.get("/tasks/active", response_model=TaskPage)
async def active_tasks(
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    user_id: str | None = None,
    capability: str | None = None,
    svc: AdminService = Depends(get_admin_service),
) -> TaskPage:
    """ALL users' tasks that are not finished (queued, running, paused, retrying...)."""
    return await svc.active_tasks(offset=offset, limit=limit, user_id=user_id, capability=capability)


# NOTE: listing/inspecting arbitrary tasks is served by the existing GET /system/tasks[/{id}]
# (api/routes/system.py); only the active-across-users view and audited actions live here.


async def _task_action(svc: AdminService, admin_id: str, task_id: str, action: str) -> TaskActionResponse:
    tm = svc.tm
    try:
        if action == "kill":
            current = await tm.store.require(task_id)
            rid, _, spec = (current.idempotency_key or "").partition(":")
            if rid and spec and not current.terminal:
                # A DAG node: kill through the scheduler so the node's own future is unwound too
                # (cancelling only the runtime task can lose a race with its start-up).
                await svc.dag.cancel(rid, spec)
            task = await tm.cancel(task_id, reason=f"Killed by admin {admin_id}")
        else:
            task = await getattr(tm, action)(task_id)
    except TaskNotFoundError as exc:
        raise HTTPException(404, detail=ErrorDetail(message="Task not found").model_dump()) from exc
    except InvalidTaskTransition as exc:
        # Same rules as the user API: a capability that can't be cancelled/paused is refused here too.
        raise HTTPException(
            409,
            detail=ErrorDetail(
                message=getattr(exc, "message", None) or str(exc), code=getattr(exc, "code", "invalid_state")
            ).model_dump(),
        ) from exc
    svc.audit(admin_id, f"task_{action}", task_id=task_id)
    return TaskActionResponse(task=AdminTask.from_task(task))


@router.post("/tasks/{task_id}/kill", response_model=TaskActionResponse)
async def kill_task(
    task_id: str, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> TaskActionResponse:
    """Cancel a task wherever it is running (the device is told to stop). If it belongs to a DAG,
    its dependents are skipped and independent nodes are untouched."""
    return await _task_action(svc, admin_id, task_id, "kill")


@router.post("/tasks/{task_id}/pause", response_model=TaskActionResponse)
async def pause_task(
    task_id: str, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> TaskActionResponse:
    return await _task_action(svc, admin_id, task_id, "pause")


@router.post("/tasks/{task_id}/resume", response_model=TaskActionResponse)
async def resume_task(
    task_id: str, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> TaskActionResponse:
    return await _task_action(svc, admin_id, task_id, "resume")


@router.post("/tasks/{task_id}/retry", response_model=TaskActionResponse)
async def retry_task(
    task_id: str, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> TaskActionResponse:
    return await _task_action(svc, admin_id, task_id, "retry")


# ---------------------------------------------------------------------- DAGs


@router.get("/dags", response_model=DagListResponse)
async def list_dags(
    active_only: bool = False,
    days: float | None = Query(None, gt=0),
    limit: int = Query(500, ge=1, le=5000),
    svc: AdminService = Depends(get_admin_service),
) -> DagListResponse:
    """Live runs, then finished runs newest first. `days` limits how far back (default: the whole retained
    history, i.e. the task cleanup window); older runs than that are deleted."""
    return DagListResponse(
        runs=await svc.dag.list_runs(active_only=active_only, days=days, limit=limit),
        retention_days=svc.history.retention_days if svc.history else None,
    )


@router.get("/dags/{request_id}", response_model=DagSnapshot)
async def get_dag(request_id: str, svc: AdminService = Depends(get_admin_service)) -> DagSnapshot:
    snap = await svc.dag.snapshot(request_id)
    if snap is None:
        raise HTTPException(
            404, detail=ErrorDetail(message="No such DAG run (it may have aged out of history)").model_dump()
        )
    return snap


@router.post("/dags/{request_id}/tasks/{spec_id}/kill", response_model=NodeKillResponse)
async def kill_dag_node(
    request_id: str,
    spec_id: str,
    admin_id: str = Depends(get_current_admin),
    svc: AdminService = Depends(get_admin_service),
) -> NodeKillResponse:
    """Kill ONE node (running or still pending). Independent nodes keep running."""
    outcome = await svc.dag.cancel(request_id, spec_id)
    if outcome == CancelOutcome.NOT_FOUND:
        raise HTTPException(404, detail=ErrorDetail(message="No such live DAG node").model_dump())
    svc.audit(admin_id, "dag_node_kill", request_id=request_id, spec_id=spec_id, outcome=outcome.value)
    return NodeKillResponse(request_id=request_id, spec_id=spec_id, outcome=outcome)


@router.post("/dags/{request_id}/kill", response_model=KillRunResult)
async def kill_dag(
    request_id: str, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> KillRunResult:
    """Kill every unfinished node of a run."""
    result = await svc.dag.kill_run(request_id)
    if result is None:
        raise HTTPException(404, detail=ErrorDetail(message="No such live DAG run").model_dump())
    svc.audit(
        admin_id, "dag_kill", request_id=request_id, running=result.cancelled_running, pending=result.cancelled_pending
    )
    return result


# ----------------------------------------------------------------------- run


@router.post("/run/goal", response_model=RunAccepted, status_code=202)
async def run_goal(
    req: RunGoalRequest, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> RunAccepted:
    """Run a natural-language goal through the orchestrator in the background. The plan's DAG
    appears under /dags/{request_id} once planning is done."""
    return await svc.run_goal(admin_id, req)


@router.post("/run/dag", response_model=RunAccepted, status_code=202)
async def run_dag(
    req: RunDagRequest, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> RunAccepted:
    try:
        return await svc.run_dag(admin_id, req)
    except AdminError as exc:
        raise _fail(exc) from exc


@router.post("/run/demo/{kind}", response_model=RunAccepted, status_code=202)
async def run_demo(
    kind: DemoKind,
    scale: float = Query(1.0, gt=0, le=1.0, description="shrink all durations (0.1 = 10x faster)"),
    admin_id: str = Depends(get_current_admin),
    svc: AdminService = Depends(get_admin_service),
) -> RunAccepted:
    try:
        return await svc.run_demo(admin_id, kind, scale)
    except AdminError as exc:
        raise _fail(exc) from exc


# -------------------------------------------------------------------- events


@router.get("/events/history")
async def events_history(
    days: float | None = Query(None, gt=0),
    since: float | None = None,
    until: float | None = None,
    text: str = Query("", max_length=200),
    limit: int = Query(500, ge=1, le=5000),
    svc: AdminService = Depends(get_admin_service),
) -> dict[str, Any]:
    """Recorded task.* / dag.* events, oldest first (the newest `limit` in the window). The same events the
    live stream sends, kept for the retention window so the Events tab is not empty when opened later."""
    if svc.history is None:
        return {"retention_days": None, "events": [], "enabled": False}
    return {
        "retention_days": svc.history.retention_days,
        "enabled": True,
        "events": svc.history.read_events(days=days, since=since, until=until, text=text, limit=limit),
    }


@router.get("/history/info")
async def history_info(svc: AdminService = Depends(get_admin_service)) -> dict[str, Any]:
    return svc.history.info() if svc.history else {"enabled": False}


@router.get("/events")
async def events(request: Request, svc: AdminService = Depends(get_admin_service)) -> StreamingResponse:
    """SSE of task.* and dag.* events from ALL sessions. The client authenticates with the
    Authorization header (fetch streaming) — no token in the URL."""
    stream = AdminEventStream(svc.orchestrator.event_bus)
    flag = getattr(getattr(request.app.state, "context", None), "shutting_down", None)
    stop = flag if isinstance(flag, asyncio.Event) else None  # ends the stream when shutdown begins (ISS-0445)

    async def body() -> AsyncIterator[str]:
        async with stream:
            async for frame in admin_sse(stream, is_disconnected=request.is_disconnected, stop=stop):
                yield frame

    return StreamingResponse(
        body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


# --------------------------------------------------------------- test helpers


def _voice(svc: AdminService) -> Any:
    v = svc.voice
    if v is None or not v.available:
        raise HTTPException(
            503,
            detail=ErrorDetail(
                message="voice is unavailable: " + (v.unavailable_reason if v else "not configured")
            ).model_dump(),
        )
    return v


@router.get("/test/voice-status", response_model=VoiceStatus)
async def voice_status(svc: AdminService = Depends(get_admin_service)) -> VoiceStatus:
    v = svc.voice
    cfg = v.config if v else None
    ok = bool(v and v.available)
    return VoiceStatus(
        available=ok,
        reason="" if ok else (v.unavailable_reason if v else "voice is not configured"),
        stt=v.stt.name if ok else None,
        tts=v.tts.name if ok else None,
        partial_transcripts=bool(ok and v.stt.supports_partials),
        input_sample_rate=cfg.input_sample_rate if cfg else 16000,
        output_sample_rate=(v.tts.sample_rate if ok else (cfg.output_sample_rate if cfg else 24000)),
    )


@router.post("/test/tts", responses={200: {"content": {"audio/wav": {}}}})
async def test_tts(
    req: TtsRequest, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> Response:
    """Speak ``text`` with the configured TTS provider; returns a WAV file."""
    if len(req.text) > svc.config.max_test_text_chars:
        raise HTTPException(
            413,
            detail=ErrorDetail(message=f"text too long (max {svc.config.max_test_text_chars} characters)").model_dump(),
        )
    v = _voice(svc)
    chunks, total = [], 0
    max_bytes = int(MAX_TTS_SECONDS * v.tts.sample_rate * 2)
    try:
        import contextlib

        async with contextlib.aclosing(v.tts.synthesize(req.text, voice=req.voice, language=None)) as audio:
            async for pcm in audio:
                total += len(pcm)
                if total > max_bytes:
                    break
                chunks.append(pcm)
    except Exception as exc:
        logger.warning("admin tts test failed: {}", exc)
        raise HTTPException(502, detail=ErrorDetail(message=f"TTS failed: {exc}").model_dump()) from exc
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(v.tts.sample_rate)
        w.writeframes(b"".join(chunks))
    svc.audit(admin_id, "test_tts", chars=len(req.text), provider=v.tts.name)
    return Response(content=buf.getvalue(), media_type="audio/wav")


class VoiceSampleRequest(BaseModel):
    voice: str


@router.post("/test/voice-sample", responses={200: {"content": {"audio/wav": {}}}})
async def test_voice_sample(
    req: VoiceSampleRequest, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> Response:
    """Preview one Piper or Kokoro voice before saving it in Settings. Any catalog voice of the RUNNING engine (a Piper
    voice is downloaded on first use); 202 = still getting it ready, ask again in a few seconds."""
    from pai.api.routes.voice import sample_response
    from pai.config.models.voice import TTSProviderName
    from pai.config.models.voice_catalog import kokoro_voice_choices, piper_voice_choices

    v = _voice(svc)
    is_kokoro = v.tts.name == TTSProviderName.KOKORO
    if not is_kokoro and not hasattr(v.tts, "permit"):
        raise HTTPException(
            409,
            detail=ErrorDetail(
                message="Voice samples need Piper or Kokoro as the running text-to-speech engine (save the setting and reload first)."
            ).model_dump(),
        )
    catalog = kokoro_voice_choices() if is_kokoro else piper_voice_choices()
    if req.voice not in {c["value"] for c in catalog} and req.voice != getattr(v.tts, "default_voice", None):
        raise HTTPException(422, detail=ErrorDetail(message="that is not a voice from the list").model_dump())
    if not is_kokoro:  # Piper loads only the voices it was given; Kokoro has them all on the server
        v.tts.permit(req.voice)
    svc.audit(admin_id, "test_voice_sample", voice=req.voice)
    return await sample_response(v, req.voice)


async def _read_capped(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(413, detail=ErrorDetail(message=f"upload too large (max {limit} bytes)").model_dump())
    return bytes(data)


def _to_mono_pcm16(raw: bytes, content_type: str, sample_rate: int) -> tuple[bytes, int]:
    """WAV (any rate, mono/stereo, 16-bit) or raw PCM16 mono -> (PCM16 mono, rate)."""
    if "wav" in content_type or raw[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(raw)) as w:
                if w.getsampwidth() != _PCM16_SAMPLE_WIDTH_BYTES:
                    raise ValueError("only 16-bit WAV is supported")
                rate, ch, frames = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
        except (wave.Error, EOFError, ValueError) as exc:
            raise HTTPException(415, detail=ErrorDetail(message=f"unreadable WAV: {exc}").model_dump()) from exc
        if ch == _STEREO_CHANNELS:
            x = np.frombuffer(frames[: len(frames) // 4 * 4], dtype="<i2").reshape(-1, 2).mean(axis=1)
            frames = x.astype("<i2").tobytes()
        elif ch != 1:
            raise HTTPException(415, detail=ErrorDetail(message="only mono or stereo audio is supported").model_dump())
        return frames, rate
    return raw[: len(raw) // 2 * 2], sample_rate


# A speech clip may exceed the app-wide body limit; admin.max_test_upload_bytes is still checked below (ISS-0444).
_STT_UPLOAD_CEILING = 64 * 1024 * 1024


@router.post("/test/stt", response_model=SttResponse, max_body_size=_STT_UPLOAD_CEILING)
async def test_stt(
    request: Request,
    sample_rate: int = Query(16000, ge=8000, le=48000),
    admin_id: str = Depends(get_current_admin),
    svc: AdminService = Depends(get_admin_service),
) -> SttResponse:
    """Transcribe an uploaded clip. Body = raw bytes: a WAV file (audio/wav) or raw PCM16 mono
    (application/octet-stream, rate from ?sample_rate=)."""
    import time

    v = _voice(svc)
    raw = await _read_capped(request, svc.config.max_test_upload_bytes)
    if not raw:
        raise HTTPException(400, detail=ErrorDetail(message="empty body").model_dump())
    pcm, rate = _to_mono_pcm16(raw, request.headers.get("content-type", ""), sample_rate)
    pcm = resample(pcm, rate, STT_TARGET_RATE)
    t0 = time.perf_counter()
    stream = await v.stt.open(sample_rate=STT_TARGET_RATE, language=None)
    try:
        for i in range(0, len(pcm), 3200):  # 100 ms frames, like a live mic
            await stream.push(pcm[i : i + 3200])
        text = await stream.finish()
    finally:
        await stream.aclose()
    svc.audit(admin_id, "test_stt", bytes=len(raw), provider=v.stt.name)
    return SttResponse(
        text=text,
        audio_seconds=round(len(pcm) / 2 / STT_TARGET_RATE, 2),
        elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
        provider=v.stt.name,
    )


_LLM_TEST_ROLES = tuple(str(r) for r in LLMRouteName)  # every route of the catalogue (PAI-LLM-011)
_WIRE_LIMIT = 64 * 1024


def _bounded(value: Any, limit: int = _WIRE_LIMIT) -> Any:
    """The JSON as is, unless it is longer than `limit` characters: then its start as text (the window must stay small)."""
    import json

    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return {"truncated": True, "text": str(value)[:limit]}
    return value if len(text) <= limit else {"truncated": True, "text": text[:limit]}


@router.get("/system")
async def system_stats(request: Request, svc: AdminService = Depends(get_admin_service)) -> dict[str, Any]:
    """Host CPU, memory and GPUs, plus the load of the local LLM server (vLLM `/metrics`) when the `local` provider is
    configured. Read-only; the only outbound call is to the provider's own base URL."""
    from pai.llm.provider import LocalProvider
    from pai.observability.system_stats import SystemSampler

    sampler = getattr(svc, "_system_sampler", None)
    if sampler is None:
        sampler = svc._system_sampler = SystemSampler()
    base_url, model = None, ""
    try:
        llm = svc.orchestrator.planner.llm
        prov = llm.get_provider("local")
        base_url = getattr(prov.config, "base_url", None) or LocalProvider.DEFAULT_BASE_URL
        model = str(getattr(prov.config, "model_name", "") or "")
    except Exception:  # noqa: BLE001 - GPU/local-provider probe is optional; falls back to defaults
        base_url = None
    import os

    from pai.observability.system_stats import gpu_indexes_from_env

    view = await sampler.sample(base_url, model, gpu_indexes_from_env(os.environ.get("PAI_LLM_GPU_INDEXES")))
    from pai.observability.component_health import collect_health

    task_events = getattr(getattr(request.app.state, "context", None), "task_events", None)
    view["health"] = await collect_health(svc.orchestrator, svc.voice, view, task_events)
    return view


@router.get("/artifacts")
async def held_artifacts(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Files the server holds for tasks (artifact.create, staged photos): name, size, owner, time left. Metadata only:
    the admin never gets the content. They expire by themselves (about an hour)."""
    store = getattr(context.transfers, "artifacts", None)
    items = store.snapshot() if store is not None else []
    return {
        "artifacts": items,
        "count": len(items),
        "total_bytes": sum(i["size_bytes"] for i in items),
        "enabled": store is not None,
    }


#: families whose providers are `ServiceProvider`s with readiness, auto mode and probes (PAI-BIP-010)
PROVIDER_FAMILIES = ("web_search", "maps")
#: context services that describe their providers as `ProviderFamilyView`s (one per kind / side) without a probe:
#: generation (every call is paid), OCR and voice (PAI-BIP-010 phase D)
VIEW_FAMILIES = ("generation", "ocr", "voice")


@router.get("/providers")
async def service_providers(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """External-service providers, never calling a service and never returning a key (the .env variable NAME only).

    `providers`: the active provider behind each family (web search, maps, voice, generation): configured or not.
    `families`: for web search and maps, EVERY provider with its readiness, circuit state, last failure and last probe,
    and the family's mode (`auto` with its order, or the named provider); then generation (one entry per kind), OCR and
    voice (one per side) the same way. `probe` says whether the admin may probe that family's providers."""
    out = []
    for family, service in (("web_search", context.web_search), ("maps", context.maps)):
        provider = getattr(service, "provider", None)
        if provider is not None:
            out.append({"family": family, **provider.health().as_dict()})
    for family, service in (
        ("voice", getattr(context, "voice", None)),
        ("generation", getattr(context, "generation", None)),
    ):
        health = getattr(service, "health", None)
        if health is not None:
            out.extend({"family": family, **h.as_dict()} for h in health())
    families = []
    for family in PROVIDER_FAMILIES:
        service = getattr(context, family, None)
        if service is None or not hasattr(service, "readiness"):
            continue
        mode = service.mode()
        last_probes = getattr(getattr(service, "probes", None), "last", {})
        rows = []
        for ready in service.readiness():
            probe = last_probes.get(ready.provider)
            rows.append(
                {
                    **ready.model_dump(mode="json"),
                    "in_use": ready.provider in mode["order"],
                    "last_probe": probe.model_dump(mode="json") if probe is not None else None,
                }
            )
        families.append({"family": family, **mode, "probe": True, "providers": rows})
    for name in VIEW_FAMILIES:
        views = getattr(getattr(context, name, None), "family_views", None)
        if views is None:
            continue
        for view in views():
            families.append(
                {
                    "family": view.family,
                    "mode": view.mode.value,
                    "active": view.active,
                    "order": view.order,
                    "probe": view.probe_allowed,
                    "providers": [
                        {**r.model_dump(mode="json"), "in_use": r.provider in view.order, "last_probe": None}
                        for r in view.providers
                    ],
                }
            )
    return {"providers": out, "families": families}


@router.post("/providers/{family}/{provider}/probe")
async def probe_provider(
    family: str,
    provider: str,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> ProbeResult:
    """ONE minimal real call to one provider, started by the admin (never automatic): maps geocodes a fixed public
    place, search sends a fixed neutral query with limit 1. Rate limited to one per provider per minute, audited. The
    result is shown next to readiness and never changes it (only real request failures open a circuit)."""
    service = getattr(context, family, None) if family in PROVIDER_FAMILIES else None
    if service is None or provider not in getattr(service, "providers", {}):
        raise HTTPException(status_code=404, detail="no such provider")
    try:
        result: ProbeResult = await service.probe(provider)
    except ProbeRateLimitedError as exc:
        if context.admin is not None:
            context.admin.audit(admin_id, "provider_probe", family=family, provider=provider, outcome="rate_limited")
        raise HTTPException(
            status_code=429, detail=str(exc), headers={"Retry-After": str(exc.retry_after_seconds)}
        ) from exc
    if context.admin is not None:
        context.admin.audit(
            admin_id,
            "provider_probe",
            family=family,
            provider=provider,
            outcome="ok" if result.ok else (result.failure or "failed"),
        )
    return result


@router.get("/database")
async def database_health(
    request: Request, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Main database health (reachable, round trip, version, size, connections, pool) and the link to its admin
    page. Read-only; no credentials in the answer. A link that points at this machine (localhost) is rewritten to
    the host the admin used to reach THIS server, so it also works over a VPN or from another computer."""
    out = await context.database.health()
    out["admin_url"] = _reachable_admin_url(out.get("admin_url"), request.url.hostname)
    return out


@router.get("/voice")
async def voice_health(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Voice engines and their health: chosen STT/TTS, whether voice can start, local model files (present, size), live
    sessions and, for `voice.speech_to_text.provider: whisper_server`, whether the Whisper container answers. Read-only, no keys."""
    from pai.voice.health import voice_health as collect

    service = getattr(context, "voice", None)
    if service is None:
        return {"enabled": False, "available": False, "ok": False, "reason": "voice is not configured"}
    return await collect(service, service.config)


class WakeResolveBody(BaseModel):
    status: Literal["done", "rejected"]
    note: str = ""
    word_id: str | None = None


@router.get("/voice/wake-requests")
async def wake_requests(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Users' requests for a wake word of their own (newest first). Train the model with openWakeWord, put
    `<id>.onnx` / `<id>.tflite` in `voice.wake_word.custom_dir`, then mark the request done."""
    from pai.api.routes.voice import wake_store

    items = sorted(await wake_store(context).all(), key=lambda r: r.created_at, reverse=True)
    return {"requests": [r.model_dump() for r in items]}


@router.post("/voice/wake-requests/{request_id}/resolve")
async def resolve_wake_request(
    request_id: str,
    body: WakeResolveBody,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    from pai.api.routes.voice import wake_store
    from pai.voice.wake_words import WakeRequestError

    try:
        req = await wake_store(context).resolve(request_id, body.status, body.note, body.word_id)
    except WakeRequestError:
        raise HTTPException(status_code=404, detail="request not found") from None
    logger.info("wake word request {} marked {} by admin {}", request_id, body.status, admin_id[:8])
    return req.model_dump()


def _reachable_admin_url(url: str | None, host: str | None) -> str | None:
    """`http://localhost:8082/..` -> `http://<host the browser used>:8082/..`. Other hosts are left alone."""
    from urllib.parse import urlsplit, urlunsplit

    if not url or not host:
        return url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        return url
    shown = f"[{host}]" if ":" in host else host
    return urlunsplit(parts._replace(netloc=f"{shown}:{parts.port}" if parts.port else shown))


@router.get("/test/llm/info")
async def test_llm_info(
    admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> dict[str, Any]:
    """What each role of the LLM test window resolves to right now (provider, model) and whether the provider has a
    thinking switch. Read-only, no model call."""
    llm = svc.orchestrator.planner.llm
    roles = []
    for role in _LLM_TEST_ROLES:
        try:
            r = llm.resolve_route(None if role == "default" else role)
            provider = str(getattr(r.provider, "value", r.provider))
            model = str(getattr(r.model, "value", r.model) or "")
            thinking = getattr(getattr(llm.get_provider(provider), "config", None), "thinking", None)
            kind = llm.kind_of(provider)
            roles.append(
                {
                    "role": role,
                    "provider": provider,
                    "provider_kind": kind,
                    "model": model,
                    "thinking": thinking if kind == LLMProviderName.LOCAL else None,
                }
            )
        except Exception as exc:  # noqa: BLE001 - a half-configured router must not break the page
            roles.append({"role": role, "provider": "", "model": "", "thinking": None, "error": str(exc)[:200]})
    return {"roles": roles}


@router.post("/test/llm/run")
async def test_llm_run(
    req: LlmRunRequest, admin_id: str = Depends(get_current_admin), svc: AdminService = Depends(get_admin_service)
) -> dict[str, Any]:
    """One real, non-streaming call through the LLM router, returning what was asked, what the provider put on the wire,
    the raw reply and the timing, so a model/route/setting can be checked without a chat or a plan.

    Runs as the calling admin (their usage and limit apply, like any call). The wire request has no headers, so no key.
    A provider failure is a normal 200 answer with `ok: false` and the message, so the window can show it."""
    import time

    llm = svc.orchestrator.planner.llm
    route = None if req.role == "default" else req.role
    try:
        resolved = llm.resolve_route(route)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    provider = str(getattr(resolved.provider, "value", resolved.provider))
    messages = ([LLMMessage(role="system", content=req.system)] if (req.system or "").strip() else []) + [
        LLMMessage(role="user", content=req.prompt)
    ]
    extra: dict[str, Any] = {}
    if req.thinking is not None and llm.kind_of(provider) == LLMProviderName.LOCAL:
        extra["chat_template_kwargs"] = {"enable_thinking": req.thinking}
    request = LLMRequest(
        messages=messages,
        model=LLMModel(req.model.strip()) if (req.model or "").strip() else None,
        temperature=req.temperature,
        max_tokens=req.max_tokens,
        extra=extra,
    )
    svc.audit(admin_id, "test_llm_run", role=req.role, provider=provider, chars=len(req.prompt) + len(req.system or ""))

    captured: dict[str, Any] = {}
    cap_token, user_token = wire_capture.set(captured), current_user.set(admin_id)
    t0 = time.perf_counter()
    response, error = None, None
    try:
        response = await llm.generate_request(request, route=route)
    except Exception as exc:  # noqa: BLE001 - the failure is logged and returned to the admin as the test result
        logger.warning("admin llm run failed: {}", exc)
        error = f"{type(exc).__name__}: {str(exc)[:800]}"
    finally:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        for var, token in ((wire_capture, cap_token), (current_user, user_token)):
            try:
                var.reset(token)
            except ValueError:
                var.set(None)
    usage = getattr(response, "usage", None)
    return {
        "ok": error is None,
        "error": error,
        "elapsed_ms": elapsed_ms,
        "role": req.role,
        "provider": provider,
        "model": str(
            getattr(request.model, "value", request.model) or getattr(resolved.model, "value", resolved.model) or ""
        ),
        "request": {
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "extra": extra,
        },
        "response": None
        if response is None
        else {
            "content": response.content,
            "finish_reason": response.finish_reason,
            "model": str(getattr(response.model, "value", response.model)),
            "usage": None
            if usage is None
            else {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "cost_usd": usage.provider_cost_usd,
            },
        },
        "wire": {k: _bounded(v) for k, v in captured.items()} or None,
    }


@router.post("/test/llm")
async def test_llm(
    req: LlmTestRequest,
    request: Request,
    admin_id: str = Depends(get_current_admin),
    svc: AdminService = Depends(get_admin_service),
) -> StreamingResponse:
    """Stream a raw LLM completion as SSE (`delta`, `done`, `error`) — proves token streaming works."""
    import json

    svc.audit(admin_id, "test_llm", chars=len(req.prompt))
    llm = svc.orchestrator.planner.llm

    async def body() -> AsyncIterator[str]:
        try:
            async for chunk in llm.stream_request(
                LLMRequest(messages=[LLMMessage(role="user", content=req.prompt)], max_tokens=256, temperature=0.7)
            ):
                if chunk.delta:
                    yield f"event: delta\ndata: {json.dumps({'delta': chunk.delta})}\n\n"
                if chunk.finish_reason:
                    yield f"event: done\ndata: {json.dumps({'finish_reason': chunk.finish_reason})}\n\n"
                if await request.is_disconnected():
                    return
        except Exception as exc:  # noqa: BLE001 - the failure is logged and streamed to the admin as an error event
            logger.warning("admin llm test failed: {}", exc)
            yield f"event: error\ndata: {json.dumps({'message': str(exc)[:300]})}\n\n"

    return StreamingResponse(
        body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )

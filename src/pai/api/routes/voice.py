"""Realtime voice: ``WS /voice/stream`` (see pai/voice/models.py for the wire protocol)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from loguru import logger
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_user, get_db, owned_source_device
from pai.app_context import PAIAppContext, get_app_context
from pai.security.tokens.stream_ticket import authenticate_stream
from pai.storage.models import UserModel
from pai.voice import user_voice as uv
from pai.voice.models import (
    ErrorEvent,
    ServerEvent,
    SessionStart,
    client_message_adapter,
)
from pai.voice.service import VoiceService
from pai.voice.session import VoiceSession

if TYPE_CHECKING:
    from pai.voice.wake_words import WakeRequestStore

router = APIRouter(prefix="/voice", tags=["voice"])

START_TIMEOUT_SECONDS = 10.0

# WebSocket close codes (4xxx = application specific)
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_BUSY = 4429
CLOSE_UNAVAILABLE = 4503


class VoiceCapabilities(BaseModel):
    available: bool
    reason: str = ""
    stt: str | None = None
    tts: str | None = None
    partial_transcripts: bool = False
    barge_in: bool = False
    input_sample_rate: int
    output_sample_rate: int


# ------------------------------------------------------------------ wake words (detection is on the device)


class DeviceModelFile(BaseModel):
    """One file the device downloads and checks before use."""

    name: str
    url: str
    size: int
    sha256: str


class DeviceListeningModel(BaseModel):
    """A speech-to-text model the user's own device can run."""

    id: str
    label: str
    language: str
    arch: int
    files: list[DeviceModelFile]


class DeviceVoice(BaseModel):
    """A text-to-speech voice the user's own device can run."""

    id: str
    label: str
    language: str
    files: list[DeviceModelFile]


class DeviceSpeechCatalog(BaseModel):
    """What a device may download for speech without the server. The device picks by `library_version`."""

    library_version: str
    listening: list[DeviceListeningModel]
    speaking: list[DeviceVoice]


@router.get("/device-models")
async def device_speech_models(_user: str = Depends(get_current_user)) -> DeviceSpeechCatalog:
    """The speech models and voices the app can run on the device, with the size and SHA-256 every file must have."""
    from pai.config.models.moonshine_catalog import moonshine_catalog

    catalog = moonshine_catalog()

    def files(names: list[str]) -> list[DeviceModelFile]:
        return [DeviceModelFile(name=n, **catalog.files[n].model_dump()) for n in names]

    # Piper first: it is several times faster than Kokoro, which matters on a phone.
    voices = sorted(catalog.speaking, key=lambda v: v.id.startswith("kokoro_"))
    return DeviceSpeechCatalog(
        library_version=catalog.library_version,
        listening=[
            DeviceListeningModel(**m.model_dump(exclude={"files"}), files=files(m.files)) for m in catalog.listening
        ],
        speaking=[DeviceVoice(**v.model_dump(exclude={"files"}), files=files(v.files)) for v in voices],
    )


class WakeWordRequestBody(BaseModel):
    phrase: str


def wake_store(context: PAIAppContext) -> WakeRequestStore:
    """One request store per app context, built from the live voice config."""
    from pai.voice.wake_words import WakeRequestStore

    svc = _service(context)
    cfg = svc.config.wake_word if svc is not None else None
    if cfg is None:
        raise HTTPException(status_code=503, detail="voice is not configured")
    cached = getattr(context, "_wake_store", None)
    if cached is None or cached._cfg != cfg:
        cached = context._wake_store = WakeRequestStore(cfg)  # type: ignore[attr-defined]
    return cached


@router.get("/wake-words")
async def list_wake_words(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """The words the app can offer (openWakeWord's pretrained ones plus custom models an admin added) and this user's own requests."""
    from pai.voice import wake_words as ww

    svc = _service(context)
    cfg = svc.config.wake_word if svc is not None else None
    if cfg is None or not cfg.enabled:
        return {"enabled": False, "engine": ww.ENGINE, "words": [], "requests": []}
    mine = await wake_store(context).for_user(user_id)
    return {
        "enabled": True,
        "engine": ww.ENGINE,
        "words": [w.model_dump() for w in ww.all_words(cfg)],
        "requests": [r.model_dump(exclude={"user_id"}) for r in mine],
    }


@router.get("/wake-words/{word_id}/model")
async def wake_word_model(
    word_id: str,
    format: str = "onnx",
    _user: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> FileResponse:
    """A CUSTOM word's model file for the user's device (pretrained words come from the openWakeWord release)."""

    from pai.voice import wake_words as ww

    svc = _service(context)
    path = ww.model_path(svc.config.wake_word, word_id, format) if svc is not None else None
    if path is None:
        raise HTTPException(status_code=404, detail="no such wake word model")
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


@router.post("/wake-words/requests", status_code=201)
async def request_wake_word(
    body: WakeWordRequestBody,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Ask for a wake word of your own. An admin trains it with openWakeWord and adds it; you see the status in your list."""
    from pai.voice.wake_words import WakeRequestError

    svc = _service(context)
    if svc is None or not svc.config.wake_word.enabled:
        raise HTTPException(status_code=404, detail="wake words are off")
    try:
        req = await wake_store(context).submit(user_id, body.phrase)
    except WakeRequestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return req.model_dump(exclude={"user_id"})


# ------------------------------------------------------------------ the user's own assistant voice


class VoiceChoiceBody(BaseModel):
    voice: str | None = None  # empty / null = use the server's voice


class VoiceSampleBody(BaseModel):
    voice: str


SAMPLE_WAIT_SECONDS = 20.0  # how long a sample request waits for a voice that is still loading


def _voice_service(context: PAIAppContext) -> VoiceService:
    svc = _service(context)
    if svc is None or not svc.available:
        raise HTTPException(status_code=503, detail=svc.unavailable_reason if svc else "voice is not configured")
    return svc


async def _saved_voice(session: AsyncSession, user_id: str) -> str | None:
    prefs = (await session.execute(select(UserModel.voice_prefs).where(UserModel.id == user_id))).scalar_one_or_none()
    voice = prefs.get("voice") if isinstance(prefs, dict) else None
    return voice if isinstance(voice, str) else None


@router.get("/voices")
async def my_voice(
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """The voices this user may pick for the assistant, which one they use now, and whether a sample can be played."""
    svc = _voice_service(context)
    return uv.describe(svc, await _saved_voice(session, user_id))


@router.put("/voices")
async def choose_voice(
    body: VoiceChoiceBody,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Save the user's voice (empty = the server's). It applies to their next voice session; a voice that is not downloaded
    yet starts downloading now and the assistant keeps using the server's voice until it is ready."""
    svc = _voice_service(context)
    wanted = (body.voice or "").strip() or None
    if wanted is not None and wanted not in uv.allowed(svc):
        raise HTTPException(status_code=422, detail="that voice is not on offer")
    user = (await session.execute(select(UserModel).where(UserModel.id == user_id))).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    prefs = dict(user.voice_prefs or {})
    if wanted:
        prefs["voice"] = wanted
    else:
        prefs.pop("voice", None)
    user.voice_prefs = prefs or None  # a new dict: SQLAlchemy does not see an in-place change of a JSON value
    await session.flush()
    if wanted and hasattr(svc.tts, "prepare"):
        svc.tts.prepare(wanted)
    return uv.describe(svc, wanted)


@router.post("/voices/sample")
async def voice_sample(
    body: VoiceSampleBody, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> Response:
    """A short spoken sample of one voice (WAV). Only for the free local engines. 202 = the voice is still downloading or
    loading: ask again in a few seconds."""
    svc = _voice_service(context)
    if not uv.describe(svc, None)["preview"]:
        raise HTTPException(status_code=403, detail="samples are only offered for the free local voices")
    if body.voice not in uv.allowed(svc):
        raise HTTPException(status_code=422, detail="that voice is not on offer")
    if uv.too_soon(user_id):
        raise HTTPException(status_code=429, detail="one sample at a time: wait a moment")
    return await sample_response(svc, body.voice)


async def sample_response(svc: VoiceService, voice: str) -> Response:
    """WAV of ``SAMPLE_TEXT`` in ``voice``; 202 while the voice is still downloading or loading; 502 when it cannot be prepared."""
    tts = svc.tts
    if hasattr(tts, "ready") and not await tts.ready(voice, timeout=SAMPLE_WAIT_SECONDS):
        status = tts.status(voice)
        if status in ("failed", "unavailable"):
            raise HTTPException(status_code=502, detail="that voice could not be prepared on the server")
        return Response(status_code=202, content=json.dumps({"status": "preparing"}), media_type="application/json")
    pcm = b"".join([c async for c in tts.synthesize(uv.SAMPLE_TEXT, voice=voice, language=None)])
    return Response(
        content=uv.pcm_to_wav(pcm, tts.sample_rate), media_type="audio/wav", headers={"Cache-Control": "no-store"}
    )


async def _voice_for_session(context: PAIAppContext, svc: VoiceService, user_id: str) -> str | None:
    """The user's saved voice for a new session (None = the server's). Never raises: a missing database or a bad row means
    the default voice."""
    database = getattr(context, "database", None)
    if database is None:
        return None
    try:
        async with database.session() as session:
            return uv.usable_choice(svc, await _saved_voice(session, user_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("could not read the voice choice of {}: {}", user_id[:8], exc)
        return None


def _service(context: PAIAppContext) -> VoiceService | None:
    return getattr(context, "voice", None)


@router.get("/capabilities", response_model=VoiceCapabilities)
async def voice_capabilities(
    _user: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> VoiceCapabilities:
    svc = _service(context)
    if svc is None or not svc.available:
        cfg = svc.config if svc else None
        return VoiceCapabilities(
            available=False,
            reason=(svc.unavailable_reason if svc else "voice is not configured"),
            input_sample_rate=cfg.input_sample_rate if cfg else 16000,
            output_sample_rate=cfg.output_sample_rate if cfg else 24000,
        )
    return VoiceCapabilities(
        available=True,
        stt=svc.stt.name,
        tts=svc.tts.name,
        partial_transcripts=svc.stt.supports_partials,
        barge_in=svc.config.barge_in,
        input_sample_rate=svc.config.input_sample_rate,
        output_sample_rate=svc.tts.sample_rate,
    )


class _Wire:
    """Serializes writes to the socket (events and audio come from different tasks)."""

    def __init__(self, websocket: WebSocket) -> None:
        self.ws = websocket
        self._lock = asyncio.Lock()
        self.alive = True

    async def event(self, e: ServerEvent) -> None:
        if not self.alive:
            return
        async with self._lock:
            try:
                await self.ws.send_text(e.model_dump_json(exclude_none=True))
            except Exception:  # noqa: BLE001 - a dead socket marks the wire as not alive
                self.alive = False

    async def audio(self, pcm: bytes) -> None:
        if not self.alive:
            return
        async with self._lock:
            try:
                await self.ws.send_bytes(pcm)
            except Exception:  # noqa: BLE001 - a dead socket marks the wire as not alive
                self.alive = False


@router.websocket("/stream")
async def voice_stream(websocket: WebSocket) -> None:
    # ── 1. auth: Bearer header, single-use ?ticket=, or the deprecated ?token= (ISS-0442) ──
    context: PAIAppContext = websocket.app.state.context
    # Signature, expiry AND revocation: a token from before a password change is refused here too (ISS-0429).
    user_id = await authenticate_stream(context, websocket.headers, websocket.query_params)
    if user_id is None:
        await websocket.close(code=CLOSE_UNAUTHORIZED)
        return

    svc = _service(context)
    await websocket.accept()
    wire = _Wire(websocket)

    if svc is None or not svc.available or svc.stt is None or svc.tts is None:
        await wire.event(
            ErrorEvent(
                code="voice_unavailable",
                fatal=True,
                message=(svc.unavailable_reason if svc else "voice is not configured"),
            )
        )
        await websocket.close(code=CLOSE_UNAVAILABLE)
        return
    stt, tts = svc.stt, svc.tts
    if not svc.try_acquire(user_id):
        await wire.event(ErrorEvent(code="too_many_sessions", fatal=True, message="too many active voice sessions"))
        await websocket.close(code=CLOSE_BUSY)
        return

    session: VoiceSession | None = None
    try:
        # ── 2. first message must be session.start ──
        start = await _read_start(websocket, wire)
        if start is None:
            return
        chat_session_id = await svc.runner.usable_session_id(start.session_id)  # type: ignore[union-attr]
        try:
            await svc.runner.ensure_chat_session(user_id, chat_session_id)  # type: ignore[union-attr]
        except PermissionError:
            await wire.event(ErrorEvent(code="forbidden", fatal=True, message="session belongs to another user"))
            await websocket.close(code=CLOSE_FORBIDDEN)
            return

        voice_session_id = uuid.uuid4().hex
        input_rate = start.input_sample_rate or svc.config.input_sample_rate
        session = VoiceSession(
            config=svc.config,
            stt=stt,
            tts=tts,
            runner=svc.runner,  # type: ignore[arg-type]
            user_id=user_id,
            chat_session_id=chat_session_id,
            # The claimed source device must be the caller's own (ISS-0429, like chat's ISS-0189): it feeds the
            # remote-access rule, so someone else's or an unknown id becomes "no source device".
            device_id=await owned_source_device(context, user_id, start.device_id),
            send_event=wire.event,
            send_audio=wire.audio,
            input_sample_rate=input_rate,
            language=start.language,
            voice=start.voice or await _voice_for_session(context, svc, user_id),
            vad_sensitivity=start.vad_sensitivity,
            vad_pause=start.vad_pause,
            spoken_status=start.spoken_status,
            on_close=lambda reason: _close_socket(websocket),
            event_bus=getattr(getattr(context, "orchestrator", None), "event_bus", None),
            usage_guard=getattr(getattr(context, "orchestrator", None), "usage_guard", None),
        )
        svc.register(session)
        await wire.event(
            svc.ready_event(voice_session_id=voice_session_id, chat_session_id=chat_session_id, input_rate=input_rate)
        )
        await session.start()
        logger.info(
            "voice session {} started (user={} chat={} client={})",
            voice_session_id,
            user_id[:8],
            chat_session_id,
            start.client.name,
        )

        # ── 3. pump frames ──
        while wire.alive and not session._closed:
            try:
                message = await websocket.receive()
            except WebSocketDisconnect:
                break
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                await session.on_audio(message["bytes"])
            elif message.get("text") is not None:
                try:
                    msg = client_message_adapter.validate_json(message["text"])
                except (ValidationError, json.JSONDecodeError) as exc:
                    await wire.event(ErrorEvent(code="bad_message", message=str(exc)[:200]))
                    continue
                if isinstance(msg, SessionStart):
                    await wire.event(ErrorEvent(code="already_started", message="session already started"))
                    continue
                await session.on_message(msg)
    except Exception:  # noqa: BLE001 - the crash is logged and the client gets an internal error event
        logger.exception("voice stream crashed")
        await wire.event(ErrorEvent(code="internal", message="internal error", fatal=True))
    finally:
        try:
            if session is not None:
                await session.close("disconnected" if wire.alive else "socket_error")
        finally:  # also when this handler is stopped while the session closes: a slot that stays taken locks the user out
            if session is not None:
                svc.unregister(session)
            svc.release(user_id)
        with contextlib.suppress(Exception):
            await websocket.close()


async def _close_socket(websocket: WebSocket) -> None:
    """Once the session has ended (client left, idle timeout, server shutdown) the socket
    must go too — otherwise the receive loop would wait on a dead conversation."""
    with contextlib.suppress(Exception):
        await websocket.close(code=1001)


async def _read_start(websocket: WebSocket, wire: _Wire) -> SessionStart | None:
    try:
        message = await asyncio.wait_for(websocket.receive(), timeout=START_TIMEOUT_SECONDS)
    except TimeoutError:
        await wire.event(ErrorEvent(code="start_timeout", fatal=True, message="send session.start first"))
        return None
    except WebSocketDisconnect:
        return None
    text = message.get("text")
    if text is None:
        await wire.event(ErrorEvent(code="bad_start", fatal=True, message="first frame must be session.start"))
        return None
    try:
        msg = client_message_adapter.validate_json(text)
    except (ValidationError, json.JSONDecodeError):
        msg = None
    if not isinstance(msg, SessionStart):
        await wire.event(ErrorEvent(code="bad_start", fatal=True, message="first message must be session.start"))
        return None
    return msg

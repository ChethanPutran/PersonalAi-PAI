"""One realtime voice conversation (transport-agnostic).

            mic PCM ─► VAD ─► STT stream ─► transcript ─► TurnRunner (orchestrator, streamed)
                                                              │ text deltas
            speaker ◄─ PCM ◄─ TTS ◄─ SpeechChunker (sentences) ◄┘

Everything is streaming: audio is fed to STT while the user talks (partials), the reply is
spoken sentence by sentence while the LLM is still generating, and the user can interrupt
(barge-in) at any moment — the in-flight LLM stream, TTS and upstream connections are
cancelled immediately and the client is told to drop its queued audio.

The session talks to the outside world only through ``send_event`` / ``send_audio``
callbacks, so it is tested without sockets and reused by any transport.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Protocol

from loguru import logger
from pydantic import BaseModel

from pai.config.models.voice import VoiceConfig
from pai.llm.cost import current_user
from pai.llm.limits import UsageLimitExceeded
from pai.observability import get_tracer
from pai.orchestration.streaming import ReplySink
from pai.voice import usage as voice_usage
from pai.voice.audio import pcm_duration_ms
from pai.voice.chunker import SpeechChunker, speakable
from pai.voice.models import (
    ApprovalRequested,
    ApprovalResolved,
    AssistantAudioEnd,
    AssistantAudioStart,
    AssistantInterrupted,
    AssistantSpeak,
    AssistantSpeakEnd,
    AssistantStatus,
    AssistantTextDelta,
    AssistantTextDone,
    ClientMessage,
    ErrorEvent,
    InputSpeech,
    InputText,
    InterruptReason,
    OutputProgress,
    Ping,
    Pong,
    ResponseCancel,
    ServerEvent,
    SessionEnd,
    SessionEnded,
    SessionUpdate,
    SpeechPlace,
    SpeechStarted,
    SpeechStopped,
    StateChanged,
    TranscriptFinal,
    TranscriptPartial,
    VoiceState,
)
from pai.voice.protocols import STTProvider, STTStream, TTSProvider
from pai.voice.providers.errors import VoiceProviderError
from pai.voice.vad import EnergyVAD, VadEventKind
from pai.voice.vad_presets import VadPause, VadSensitivity, tuned_vad

_SLOWEST_CHARS_PER_SECOND = 6
_MIN_TRANSCRIPT_CHARS = 2  # a shorter transcript is noise, not a request
_APPROVAL_REMINDERS = 3  # how often one unanswered approval is mentioned aloud
STEP_STAGE = "step"  # `assistant.status` stage for "a tool step started"; its message is the step's title
_FEED_LAG_WARN_FRAMES = 50  # ~2 s of 40 ms frames waiting for the recognizer
_MIN_ECHO_WORDS = 2  # fewer heard words cannot be judged as an echo
_ECHO_OVERLAP_RATIO = 0.8  # share of heard words the assistant just said that marks a transcript as its echo

SendEvent = Callable[[ServerEvent], Awaitable[None]]
SendAudio = Callable[[bytes], Awaitable[None]]
StatusCallback = Callable[[str, str], Awaitable[None]]


class TurnOutcome(BaseModel):
    reply: str = ""
    status: str = "completed"


class TurnRunner(Protocol):
    """Runs one user turn through the assistant, streaming the reply into ``sink``."""

    async def run_turn(
        self,
        *,
        user_id: str,
        session_id: str,
        device_id: str | None,
        text: str,
        turn_id: str,
        sink: ReplySink,
        on_status: StatusCallback,
    ) -> TurnOutcome: ...

    async def on_interrupted(
        self,
        *,
        user_id: str,
        session_id: str,
        turn_id: str,
        spoken_text: str,
    ) -> None:
        """The reply was cut off: keep only what the user actually heard."""


class _Turn:
    def __init__(self, text: str) -> None:
        self.turn_id = uuid.uuid4().hex[:12]
        self.response_id = uuid.uuid4().hex[:12]
        self.text = text
        self.task: asyncio.Task[Any] | None = None
        self.spoken: list[str] = []  # segments whose audio has started going out
        self.playback: _DevicePlayback | None = None  # set while the user's device speaks the reply
        self.segments: asyncio.Queue[str | None] | None = None  # what is spoken in this turn, in order
        self.audio_started = False
        self.finished = False
        self.speech_ended_at: float | None = None  # when the user stopped talking (VAD)
        self.stt_ms: float | None = None  # end of speech -> final transcript


class _Utterance:
    def __init__(self, turn_id: str, stream: STTStream, started_in: VoiceState) -> None:
        self.turn_id = turn_id
        self.stream = stream
        self.started_in = started_in  # state when the user began (SPEAKING => maybe echo)
        self.barged = False
        self.started_at = time.time()  # for the STT span in the turn's trace
        self.ended_at: float | None = None  # end of speech: where the user-felt latency starts
        self.partials_task: asyncio.Task[Any] | None = None
        # Microphone frames go to the recognizer from here, NOT from the receive loop: a slow engine (a large offline
        # model on a CPU) used to hold the loop, so audio piled up and the captions arrived all at once at the end.
        self.feed: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.feed_task: asyncio.Task[Any] | None = None


class _DevicePlayback:
    """A reply the user's device speaks: what was sent to it and how far it is."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.begun = 0
        self.failed = False  # the device gave up; the server speaks what it had not begun
        self.over = asyncio.Event()

    @property
    def longest_seconds(self) -> float:
        """Longer than any voice needs for what was sent: a device that went silent must not hold the turn."""
        return 20 + sum(map(len, self.sent)) / _SLOWEST_CHARS_PER_SECOND


class _SegAudio:
    """One speakable segment being synthesized: its PCM chunks arrive on ``chunks`` (None = done)."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.said = False  # its sound has started going out
        self.failed = False
        self.task: asyncio.Task[Any] | None = None


class _TurnSink:
    """ReplySink for one turn: text -> client captions + speakable segments for the TTS."""

    def __init__(self, session: VoiceSession, turn: _Turn, segments: asyncio.Queue[str | None]) -> None:
        self._s, self._turn, self._segments = session, turn, segments
        self._chunker = SpeechChunker(first_chunk_min_chars=session.config.first_chunk_min_chars)
        self.text_parts: list[str] = []

    async def on_delta(self, text: str) -> None:
        if not text:
            return
        self.text_parts.append(text)
        await self._s._emit(
            AssistantTextDelta(turn_id=self._turn.turn_id, response_id=self._turn.response_id, delta=text)
        )
        for seg in self._chunker.feed(text):
            self._segments.put_nowait(seg)

    async def on_done(self, text: str) -> None:
        for seg in self._chunker.flush():
            self._segments.put_nowait(seg)

    @property
    def text(self) -> str:
        return "".join(self.text_parts)


class VoiceSession:
    def __init__(
        self,
        *,
        config: VoiceConfig,
        stt: STTProvider,
        tts: TTSProvider,
        runner: TurnRunner,
        user_id: str,
        chat_session_id: str,
        device_id: str | None,
        send_event: SendEvent,
        send_audio: SendAudio,
        input_sample_rate: int | None = None,
        language: str | None = None,
        voice: str | None = None,
        vad_sensitivity: VadSensitivity | None = None,
        vad_pause: VadPause | None = None,
        spoken_status: bool | None = None,
        on_close: Callable[[str], Awaitable[None]] | None = None,
        event_bus: Any = None,
        usage_guard: Any = None,
    ) -> None:
        self.config = config
        self._usage_guard = usage_guard  # UsageGuard: a turn over the account's limit is refused (ISS-0080)
        self.stt, self.tts, self.runner = stt, tts, runner
        self.user_id, self.chat_session_id, self.device_id = user_id, chat_session_id, device_id
        self._send_event, self._send_audio, self._on_close = send_event, send_audio, on_close
        self._bus = event_bus
        self._bus_subs: list[Any] = []  # approval prompts of this conversation (see _on_approval_*)
        self._reminders: dict[str, asyncio.Task[Any]] = {}  # task id waiting for approval -> its spoken reminder
        self.input_rate = input_sample_rate or config.input_sample_rate
        self.language = language or config.language
        self.voice = voice  # None = each engine uses the voice from its own settings

        self.vad_sensitivity, self.vad_pause = vad_sensitivity, vad_pause
        # Say tool steps aloud: the user's own choice for this session, else the admin's default.
        self.spoken_status = config.spoken_status if spoken_status is None else spoken_status
        self.vad = EnergyVAD(tuned_vad(config.vad, vad_sensitivity, vad_pause), self.input_rate)
        self.listening = SpeechPlace.SERVER  # until the client says its device does it
        self.speaking = SpeechPlace.SERVER
        self.state = VoiceState.IDLE
        self._turn: _Turn | None = None
        self._utt: _Utterance | None = None
        self._bg: set[asyncio.Task[Any]] = set()
        self._closed = False
        self._started_at = time.monotonic()
        self._last_audio_at = time.monotonic()
        self._watchdog: asyncio.Task[Any] | None = None
        self._recent_spoken: deque[tuple[float, str]] = deque(maxlen=40)  # (time, text) the assistant said

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        # Speech-to-text and text-to-speech cost is recorded under whoever is on this call, and the tasks this session
        # starts afterwards inherit it (ISS-0080). The session runs in its own websocket task, so nothing leaks out.
        current_user.set(self.user_id)
        self._watchdog = asyncio.create_task(self._watch(), name="voice.watchdog")
        if self._bus is not None:
            try:
                self._bus_subs = [
                    await self._bus.subscribe("task.confirmation_requested", self._on_approval_requested),
                    await self._bus.subscribe("task.confirmation_resolved", self._on_approval_resolved),
                ]
            except Exception as exc:  # noqa: BLE001 - no prompts on screen, voice itself keeps working
                logger.warning("voice: approval prompts unavailable: {}", exc)
        self._prepare_voice()
        await self._emit(StateChanged(state=self.state))  # tell the client where we start

    def _prepare_voice(self) -> None:
        """Load the user's voice now, while they talk, so the first sentence does not wait for it."""
        prepare = getattr(self.tts, "prepare", None)
        if self.voice and prepare is not None:
            prepare(self.voice)

    async def close(self, reason: str = "closed") -> None:
        if self._closed:
            return
        self._closed = True
        if self._watchdog is not None and self._watchdog is not asyncio.current_task():
            self._watchdog.cancel()
        await self._cancel_turn()
        await self._drop_utterance()
        for sub in self._bus_subs:
            with contextlib.suppress(Exception):
                await self._bus.unsubscribe(sub)
        self._bus_subs = []
        for t in list(self._bg):
            t.cancel()
        await asyncio.gather(*self._bg, return_exceptions=True)
        with contextlib.suppress(Exception):
            await self._send_event(SessionEnded(reason=reason))
        if self._on_close:
            with contextlib.suppress(Exception):
                await self._on_close(reason)

    # ---------------------------------------------------------- approval prompts (shown, never spoken-approved)

    def _mine(self, data: dict[str, Any]) -> bool:
        """Same user and conversation, and asked for by this device (or by none): no other tab/device shows it."""
        if data.get("user_id") != self.user_id or data.get("session_id") != self.chat_session_id:
            return False
        by = data.get("requested_by_device")
        return not (by and self.device_id and by != self.device_id)

    async def _on_approval_requested(self, event: Any) -> None:
        d = event.data
        if self._closed or not self._mine(d):
            return
        task_id = str(d.get("task_id") or "")
        self._stop_reminding(task_id)  # a step can ask twice: the second question starts its own wait
        self._reminders[task_id] = self._spawn(self._remind_of_approval(), "voice.approval_reminder")
        await self._emit(
            ApprovalRequested(
                task_id=task_id,
                capability=str(d.get("capability") or ""),
                reason=str(d.get("reason") or ""),
                confirmation=d.get("confirmation"),
            )
        )

    async def _on_approval_resolved(self, event: Any) -> None:
        d = event.data
        if self._closed or not self._mine(d):
            return
        task_id = str(d.get("task_id") or "")
        self._stop_reminding(task_id)
        await self._emit(ApprovalResolved(task_id=task_id, outcome=str(d.get("outcome") or "")))

    def _stop_reminding(self, task_id: str) -> None:
        reminder = self._reminders.pop(task_id, None)
        if reminder is not None:
            reminder.cancel()

    async def _remind_of_approval(self) -> None:
        """Say that an approval is waiting while nobody answers it (PAI-FE-012). Only a reminder: the answer is a tap.

        Spoken for users who have the steps spoken (``spoken_status``, read each time, so switching it on during the
        wait works), after ``approval_reminder_seconds`` and then at twice the wait each time. The sentence is fixed:
        what is being approved stays on the screen, since others may hear the speaker.
        """
        wait = self.config.approval_reminder_seconds
        turn = self._turn
        if not wait or turn is None:
            return
        for _ in range(_APPROVAL_REMINDERS):
            await asyncio.sleep(wait)
            if turn is not self._turn or turn.finished or turn.segments is None:
                return  # the turn that asked is over
            if self.spoken_status:
                turn.segments.put_nowait(self.config.approval_reminder_text)
            wait *= 2

    async def _watch(self) -> None:
        lim = self.config.limits
        while not self._closed:
            await asyncio.sleep(min(1.0, lim.idle_timeout_seconds / 4))
            now = time.monotonic()
            if now - self._started_at > lim.max_session_seconds:
                return await self.close("max_session_duration")
            if now - self._last_audio_at > lim.idle_timeout_seconds:
                return await self.close("idle_timeout")

    # -------------------------------------------------------------------- inbound

    async def on_audio(self, pcm: bytes) -> None:
        """A frame of microphone audio (PCM16LE mono at ``input_rate``)."""
        if self._closed or not pcm:
            return
        if len(pcm) > self.config.limits.max_frame_bytes:
            await self._emit(ErrorEvent(code="frame_too_large", message="audio frame too large; dropped"))
            return
        self._last_audio_at = time.monotonic()
        if self.listening is SpeechPlace.DEVICE:
            return  # a frame sent before the switch; the device hears this speech itself

        for ev in self.vad.process(pcm):
            if ev.kind == VadEventKind.SPEECH_START:
                await self._begin_utterance(ev.pre_roll)
            elif ev.kind == VadEventKind.SPEECH_END:
                if ev.speech_ms < self.vad.config.min_utterance_ms:
                    await self._discard_noise()  # a click or cough, not speech
                else:
                    await self._end_utterance()

        utt = self._utt
        if utt is not None and self.vad.is_speaking:
            utt.feed.put_nowait(pcm)
            await self._maybe_barge_in(utt)
            if self.vad.speech_duration_ms >= self.config.limits.max_utterance_seconds * 1000:
                await self._end_utterance(forced=True)

    async def on_message(self, msg: ClientMessage) -> None:
        if self._closed:
            return
        if isinstance(msg, Ping):
            if self.listening is SpeechPlace.DEVICE:  # no audio arrives, so the ping is the sign that the call is alive
                self._last_audio_at = time.monotonic()
            await self._emit(Pong(id=msg.id))
        elif isinstance(msg, ResponseCancel):
            await self.interrupt(InterruptReason.CANCEL)
        elif isinstance(msg, SessionUpdate):
            self.language = msg.language or self.language
            if msg.voice and msg.voice != self.voice:
                self.voice = msg.voice
                self._prepare_voice()
            if msg.listening is not None:
                await self._set_listening(msg.listening)
            if msg.speaking is not None:
                self._set_speaking(msg.speaking)
            if msg.spoken_status is not None:
                self.spoken_status = msg.spoken_status
            if msg.vad_sensitivity or msg.vad_pause:  # takes effect from the next audio frame
                self.vad_sensitivity = msg.vad_sensitivity or self.vad_sensitivity
                self.vad_pause = msg.vad_pause or self.vad_pause
                self.vad.config = tuned_vad(self.config.vad, self.vad_sensitivity, self.vad_pause)
        elif isinstance(msg, InputSpeech):
            await self._heard_on_device(msg)
        elif isinstance(msg, OutputProgress):
            await self._played_on_device(msg)
        elif isinstance(msg, InputText):
            await self._start_turn(msg.text.strip(), reason=InterruptReason.NEW_INPUT)
        elif isinstance(msg, SessionEnd):
            await self.close("client_ended")

    # ----------------------------------------------------------- utterance (user)

    async def _set_listening(self, place: SpeechPlace) -> None:
        if place is self.listening:
            return
        self.listening = place
        await self._drop_utterance()  # half a sentence heard by the other side is not a request
        self.vad.reset()
        if self.state == VoiceState.LISTENING:
            await self._set_state(VoiceState.IDLE)

    async def _heard_on_device(self, msg: InputSpeech) -> None:
        text = msg.text.strip()
        self._last_audio_at = time.monotonic()
        if len(text) < _MIN_TRANSCRIPT_CHARS or self._is_assistant_echo(text):
            await self._emit(StateChanged(state=self.state))  # nothing follows: the client drops its live caption
            return
        turn_id = uuid.uuid4().hex[:12]
        ended_at = time.time() - msg.finalize_ms / 1000
        self._trace_span(
            turn_id,
            "voice.stt",
            start=ended_at - msg.speech_ms / 1000,
            provider=SpeechPlace.DEVICE.value,
            chars=len(text),
            finalize_ms=msg.finalize_ms,
        )
        await self._emit(TranscriptFinal(turn_id=turn_id, text=text))
        await self._start_turn(
            text, reason=InterruptReason.NEW_INPUT, turn_id=turn_id, speech_ended_at=ended_at, stt_ms=msg.finalize_ms
        )

    async def _begin_utterance(self, pre_roll: bytes) -> None:
        if self._utt is not None:
            return
        try:
            stream = await self.stt.open(sample_rate=self.input_rate, language=self.language)
        except Exception as exc:  # noqa: BLE001 - STT failure is reported to the client
            logger.warning("STT open failed: {}", exc)
            await self._emit(ErrorEvent(code="stt_unavailable", message="speech recognition is unavailable"))
            return
        turn_id = uuid.uuid4().hex[:12]
        self._utt = _Utterance(turn_id, stream, started_in=self.state)
        if pre_roll:
            self._utt.feed.put_nowait(pre_roll)
        self._utt.feed_task = self._spawn(self._feed_stt(self._utt), "voice.feed")
        self._utt.partials_task = self._spawn(self._forward_partials(self._utt), "voice.partials")
        if self.state in (VoiceState.IDLE, VoiceState.LISTENING):
            await self._set_state(VoiceState.LISTENING, turn_id)
        await self._emit(SpeechStarted(turn_id=turn_id))

    async def _feed_stt(self, utt: _Utterance) -> None:
        """Push the utterance's audio into the recognizer at the recognizer's own pace (see `_Utterance.feed`)."""
        try:
            while (pcm := await utt.feed.get()) is not None:
                await utt.stream.push(pcm)
                if utt.feed.qsize() > _FEED_LAG_WARN_FRAMES:
                    logger.warning(
                        "voice: speech recognition is {} frames behind the microphone; captions will lag. "
                        "Use a smaller or faster STT model.",
                        utt.feed.qsize(),
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported once by finish(); the loop must not die
            logger.warning("voice: feeding the recognizer failed: {}", exc)

    async def _forward_partials(self, utt: _Utterance) -> None:
        last = ""
        try:
            async for ev in utt.stream.partials():
                if ev.text and ev.text != last and self._utt is utt:
                    last = ev.text
                    await self._emit(TranscriptPartial(turn_id=utt.turn_id, text=ev.text))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - partials are best-effort
            logger.debug("partials ended: {}", exc)

    async def _maybe_barge_in(self, utt: _Utterance) -> None:
        if (
            not self.config.barge_in
            or utt.barged
            or self.state not in (VoiceState.SPEAKING, VoiceState.THINKING)
            or self.vad.voiced_duration_ms < self.config.barge_in_min_speech_ms
        ):
            return
        utt.barged = True
        await self.interrupt(InterruptReason.BARGE_IN)

    async def _end_utterance(self, forced: bool = False) -> None:
        utt, self._utt = self._utt, None
        if utt is None:
            return
        if forced:
            self.vad.reset()
        utt.ended_at = time.time()
        await self._emit(SpeechStopped(turn_id=utt.turn_id))
        # Finalize off the audio path so the next frames are not blocked behind the STT.
        self._spawn(self._finalize(utt), "voice.finalize")

    async def _finalize(self, utt: _Utterance) -> None:
        stt_usage: dict[str, Any] = {}
        try:
            utt.feed.put_nowait(None)  # everything the user said is still queued: let the recognizer take it first
            if utt.feed_task:
                await utt.feed_task
            with voice_usage.collect() as used:
                text = (await utt.stream.finish()).strip()
            stt_usage = voice_usage.summarize(used)
        except Exception as exc:  # noqa: BLE001 - STT failure yields an empty transcript
            logger.warning("STT finish failed: {}", exc)
            text = ""
            # Say so: otherwise the client just keeps showing "listening" while every utterance is lost.
            detail = str(exc) if isinstance(exc, VoiceProviderError) else "an internal error"
            await self._emit(ErrorEvent(code="stt_failed", message=f"I couldn't transcribe that: {detail}."))
        finally:
            with contextlib.suppress(Exception):
                await utt.stream.aclose()
            if utt.partials_task:
                utt.partials_task.cancel()
        # Speech picked up while the assistant was talking that never grew into a real
        # barge-in is almost always the assistant's own voice leaking in: ignore it.
        echo = utt.started_in == VoiceState.SPEAKING and not utt.barged
        if not echo and text and self._is_assistant_echo(text):
            logger.debug("voice: dropped transcript that repeats the assistant's own speech: {!r}", text[:80])
            echo = True
        if self._closed or not text or len(text) < _MIN_TRANSCRIPT_CHARS or echo:
            if self.state == VoiceState.LISTENING:
                await self._set_state(VoiceState.IDLE)
            return
        stt_ms = None if utt.ended_at is None else (time.time() - utt.ended_at) * 1000
        # `start` is when the user began talking, so this span includes the speech itself: the time
        # the user waits for the transcript is `finalize_ms` (end of speech -> final text).
        self._trace_span(
            utt.turn_id,
            "voice.stt",
            start=utt.started_at,
            provider=getattr(self.stt, "name", type(self.stt).__name__),
            chars=len(text),
            finalize_ms=None if stt_ms is None else round(stt_ms),
            **stt_usage,
        )
        await self._emit(TranscriptFinal(turn_id=utt.turn_id, text=text))
        await self._start_turn(
            text, reason=InterruptReason.NEW_INPUT, turn_id=utt.turn_id, speech_ended_at=utt.ended_at, stt_ms=stt_ms
        )

    _ECHO_WINDOW_S = 25.0

    def _is_assistant_echo(self, text: str) -> bool:
        """True when `text` is (mostly) words the assistant itself just spoke: its voice leaking
        back into the microphone. Also catches the tail of the playback after the state went idle."""

        def words(t: str) -> list[str]:
            return re.findall(r"[a-z0-9']+", t.lower())

        heard = words(text)
        if len(heard) < _MIN_ECHO_WORDS:
            return False
        now = time.monotonic()
        said = {w for ts, t in self._recent_spoken if now - ts <= self._ECHO_WINDOW_S for w in words(t)}
        if not said:
            return False
        return sum(1 for w in heard if w in said) / len(heard) >= _ECHO_OVERLAP_RATIO

    async def _discard_noise(self) -> None:
        """The VAD fired on something too short to be speech: close it without transcribing or answering."""
        utt = self._utt
        if utt is None:
            return
        await self._drop_utterance()
        await self._emit(SpeechStopped(turn_id=utt.turn_id))
        if self.state == VoiceState.LISTENING:
            await self._set_state(VoiceState.IDLE)

    async def _drop_utterance(self) -> None:
        utt, self._utt = self._utt, None
        if utt is None:
            return
        if utt.feed_task:
            utt.feed_task.cancel()
        if utt.partials_task:
            utt.partials_task.cancel()
        with contextlib.suppress(Exception):
            await utt.stream.aclose()

    # ------------------------------------------------------------- turn (assistant)

    async def _start_turn(
        self,
        text: str,
        *,
        reason: InterruptReason,
        turn_id: str | None = None,
        speech_ended_at: float | None = None,
        stt_ms: float | None = None,
    ) -> None:
        if not text:
            return
        if self._usage_guard is not None:
            try:
                await self._usage_guard.check(self.user_id)
            except UsageLimitExceeded as exc:
                await self._emit(ErrorEvent(code="usage_limit_exceeded", message=str(exc)))
                if self.state == VoiceState.LISTENING:
                    await self._set_state(VoiceState.IDLE)
                return
        await self.interrupt(reason)  # a new request replaces a running one
        turn = _Turn(text)
        turn.speech_ended_at, turn.stt_ms = speech_ended_at, stt_ms
        if turn_id:
            turn.turn_id = turn_id
        self._turn = turn
        await self._set_state(VoiceState.THINKING, turn.turn_id)
        turn.task = asyncio.create_task(self._run_turn(turn), name=f"voice.turn.{turn.turn_id}")

    async def _run_turn(self, turn: _Turn) -> None:
        segments: asyncio.Queue[str | None] = asyncio.Queue()
        turn.segments = segments
        sink = _TurnSink(self, turn, segments)
        speaker = asyncio.create_task(self._speak(turn, segments), name="voice.speak")
        filler = self._spawn(self._filler(turn, segments), "voice.filler") if self.config.thinking_filler else None

        last_spoken_step = ""

        async def on_status(stage: str, message: str) -> None:
            nonlocal last_spoken_step
            await self._emit(AssistantStatus(turn_id=turn.turn_id, stage=stage, message=message))
            # A step title is spoken only while the reply has not started, so it never cuts into a sentence, and
            # never twice in a row. It goes through the same speaker, so it also counts as the assistant's own
            # words for the echo check.
            if (
                self.spoken_status
                and stage == STEP_STAGE
                and message
                and message != last_spoken_step
                and not sink.text
                and not turn.finished
            ):
                last_spoken_step = message
                segments.put_nowait(message.rstrip(".") + ".")

        try:
            outcome = await self.runner.run_turn(
                user_id=self.user_id,
                session_id=self.chat_session_id,
                device_id=self.device_id,
                text=turn.text,
                turn_id=turn.turn_id,
                sink=sink,
                on_status=on_status,
            )
            if not sink.text and outcome.reply:  # nothing streamed (command, error...): speak it
                await sink.on_delta(outcome.reply)
            await sink.on_done(sink.text)
            segments.put_nowait(None)
            await speaker
            turn.finished = True
            await self._emit(AssistantTextDone(turn_id=turn.turn_id, response_id=turn.response_id, text=sink.text))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - turn failure is logged and ends the turn
            logger.exception("voice turn failed: {}", exc)
            segments.put_nowait(None)
            await self._emit(ErrorEvent(code="turn_failed", message="something went wrong with that request"))
        finally:
            for t in (speaker, filler):
                if t is not None and not t.done():
                    t.cancel()
            await asyncio.gather(speaker, return_exceptions=True)
            if self._turn is turn:
                self._turn = None
                if not self._closed:
                    await self._set_state(VoiceState.IDLE)

    async def _filler(self, turn: _Turn, segments: asyncio.Queue[str | None]) -> None:
        await asyncio.sleep(self.config.thinking_filler_after_seconds)
        if not turn.audio_started and not turn.finished:
            segments.put_nowait(self.config.thinking_filler)

    def _trace_span(
        self, turn_id: str, name: str, *, start: float, error: str | None = None, **attributes: object
    ) -> None:
        """Record a voice step (STT / TTS) in the turn's trace (its id is the turn id). Never breaks the call."""
        try:
            get_tracer().record_span(
                turn_id, name, start=start, attributes={"user_id": self.user_id, **attributes}, error=error
            )
        except Exception as exc:  # noqa: BLE001 - tracing must never break a turn
            logger.debug("voice trace span failed: {}", exc)

    def _set_speaking(self, place: SpeechPlace) -> None:
        self.speaking = place
        playback = self._turn.playback if self._turn else None
        if place is SpeechPlace.SERVER and playback is not None:
            playback.failed = True
            playback.over.set()

    async def _speak(self, turn: _Turn, segments: asyncio.Queue[str | None]) -> None:
        """Speak the reply where the user wants it; what the device cannot finish is spoken from here."""
        unspoken: list[str] = []
        if self.speaking is SpeechPlace.DEVICE:
            unspoken, ended = await self._speak_on_device(turn, segments)
            if ended:
                if not unspoken:
                    return
                segments.put_nowait(None)
        await self._speak_here(turn, segments, unspoken)

    async def _speak_on_device(self, turn: _Turn, segments: asyncio.Queue[str | None]) -> tuple[list[str], bool]:
        """Send the pieces as text and wait until they were played.

        Returns the pieces the device did not begin (empty unless it gave up) and whether ``segments`` is used up."""
        playback = turn.playback = _DevicePlayback()
        started = time.time()
        while (segment := await segments.get()) is not None:
            text = speakable(segment)
            if not text:
                continue
            playback.sent.append(text)
            if playback.failed:
                return playback.sent[playback.begun :], False
            await self._emit(AssistantSpeak(response_id=turn.response_id, segment=len(playback.sent) - 1, text=text))
        await self._emit(AssistantSpeakEnd(response_id=turn.response_id))
        if playback.sent:
            try:
                await asyncio.wait_for(playback.over.wait(), playback.longest_seconds)
            except TimeoutError:
                logger.warning("voice: the device never said that it finished speaking")
        self._trace_span(
            turn.turn_id,
            "voice.tts",
            start=started,
            error="the device gave up; the server speaks the rest" if playback.failed else None,
            provider=SpeechPlace.DEVICE.value,
            chars=sum(map(len, playback.sent)),
        )
        return (playback.sent[playback.begun :] if playback.failed else []), True

    async def _played_on_device(self, msg: OutputProgress) -> None:
        turn = self._turn
        if turn is None or turn.playback is None or turn.response_id != msg.response_id:
            return  # about a reply that was interrupted meanwhile
        playback = turn.playback
        begun = min(msg.begun, len(playback.sent))
        for text in playback.sent[playback.begun : begun]:
            self._said(turn, text)
        playback.begun = max(playback.begun, begun)
        if begun and not turn.audio_started:
            await self._first_sound(turn)
        if msg.done:
            playback.over.set()

    def _said(self, turn: _Turn, text: str) -> None:
        turn.spoken.append(text)
        self._recent_spoken.append((time.monotonic(), text))

    async def _first_sound(self, turn: _Turn) -> None:
        turn.audio_started = True
        await self._set_state(VoiceState.SPEAKING, turn.turn_id)
        if turn.speech_ended_at is not None:  # what the user actually waited
            self._trace_span(
                turn.turn_id,
                "voice.latency",
                start=turn.speech_ended_at,
                stt_finalize_ms=None if turn.stt_ms is None else round(turn.stt_ms),
                first_audio_after_speech_end_ms=round((time.time() - turn.speech_ended_at) * 1000),
            )

    async def _speak_here(self, turn: _Turn, segments: asyncio.Queue[str | None], first: list[str]) -> None:
        """Turn ``first`` and then the segments into audio, in order, with the NEXT segments already being synthesized.

        A remote TTS answers one request per segment in seconds. Synthesizing a segment only after the
        previous one was sent leaves an audible gap at every sentence; here up to ``tts_prefetch``
        segments are synthesized at once while playback stays strictly in order."""
        started = False
        order: asyncio.Queue[_SegAudio | None] = asyncio.Queue()  # playback order
        gate = asyncio.Semaphore(max(1, self.config.tts_prefetch))  # syntheses in flight (FIFO)
        synth_tasks: list[asyncio.Task[Any]] = []

        async def synth(seg: _SegAudio) -> None:
            async with gate:
                t0 = time.time()
                nbytes = 0
                first_ms: float | None = None
                err: str | None = None
                used_cm = voice_usage.collect()
                used = used_cm.__enter__()
                try:
                    # aclosing: cancelling between chunks must still close the upstream stream
                    async with contextlib.aclosing(
                        self.tts.synthesize(seg.text, voice=self.voice, language=self.language)
                    ) as audio:
                        async for pcm in audio:
                            if first_ms is None:
                                first_ms = (time.time() - t0) * 1000
                            nbytes += len(pcm)
                            seg.chunks.put_nowait(pcm)
                except asyncio.CancelledError:
                    err = "interrupted (barge-in or cancel)"
                    raise
                except Exception as exc:  # noqa: BLE001 - a failed segment is recorded and reported
                    err = f"{type(exc).__name__}: {exc}"
                    seg.failed = True
                    logger.warning("TTS failed for a segment: {}", exc)
                finally:
                    used_cm.__exit__(None, None, None)
                    seg.chunks.put_nowait(None)
                    self._trace_span(
                        turn.turn_id,
                        "voice.tts",
                        start=t0,
                        error=err,
                        provider=getattr(self.tts, "name", type(self.tts).__name__),
                        chars=len(seg.text),
                        audio_ms=round(pcm_duration_ms(nbytes, self.tts.sample_rate)),
                        first_audio_ms=None if first_ms is None else round(first_ms),
                        **voice_usage.summarize(used),
                    )

        async def feed() -> None:
            waiting = deque(first)
            try:
                while True:
                    seg = waiting.popleft() if waiting else await segments.get()
                    if seg is None:
                        break
                    text = speakable(seg)
                    if not text:
                        continue
                    item = _SegAudio(text)
                    item.task = asyncio.create_task(synth(item), name="voice.tts.synth")
                    synth_tasks.append(item.task)
                    order.put_nowait(item)
            finally:
                order.put_nowait(None)

        feeder = asyncio.create_task(feed(), name="voice.tts.feed")
        try:
            while True:
                item = await order.get()
                if item is None:
                    break
                while True:
                    pcm = await item.chunks.get()
                    if pcm is None:
                        break
                    if not started:
                        started = True
                        await self._emit(
                            AssistantAudioStart(response_id=turn.response_id, sample_rate=self.tts.sample_rate)
                        )
                        if turn.audio_started:  # the device began this reply
                            await self._set_state(VoiceState.SPEAKING, turn.turn_id)
                        else:
                            await self._first_sound(turn)
                    if not item.said:  # per piece, not per text: a repeated sentence must count for the echo check too
                        item.said = True
                        self._said(turn, item.text)
                    await self._send_audio(pcm)
                if item.failed:
                    await self._emit(ErrorEvent(code="tts_failed", message="could not speak part of the reply"))
        finally:
            feeder.cancel()
            for t in synth_tasks:  # barge-in / cancel: stop segments still being synthesized
                if not t.done():
                    t.cancel()
            await asyncio.gather(feeder, *synth_tasks, return_exceptions=True)
            if started:
                with contextlib.suppress(Exception):
                    await self._emit(AssistantAudioEnd(response_id=turn.response_id))

    # ---------------------------------------------------------------- interruption

    async def interrupt(self, reason: InterruptReason) -> bool:
        """Stop the current response (if any). Returns True if something was running."""
        turn = self._turn
        if turn is None or turn.finished:
            return False
        spoken = " ".join(turn.spoken)
        await self._cancel_turn()
        await self._emit(AssistantInterrupted(response_id=turn.response_id, reason=reason, spoken_text=spoken))
        with contextlib.suppress(Exception):
            await self.runner.on_interrupted(
                user_id=self.user_id, session_id=self.chat_session_id, turn_id=turn.turn_id, spoken_text=spoken
            )
        if not self._closed:
            await self._set_state(VoiceState.LISTENING if self.vad.is_speaking else VoiceState.IDLE)
        return True

    async def _cancel_turn(self) -> None:
        turn, self._turn = self._turn, None
        if turn is None or turn.task is None:
            return
        turn.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await turn.task

    # --------------------------------------------------------------------- helpers

    async def _set_state(self, state: VoiceState, turn_id: str | None = None) -> None:
        if state == self.state and turn_id is None:
            return
        self.state = state
        await self._emit(StateChanged(state=state, turn_id=turn_id))

    async def _emit(self, event: ServerEvent) -> None:
        if self._closed and not isinstance(event, SessionEnded):
            return
        try:
            await self._send_event(event)
        except Exception as exc:  # noqa: BLE001 - sending is best-effort
            logger.debug("send_event failed: {}", exc)

    def _spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro, name=name)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

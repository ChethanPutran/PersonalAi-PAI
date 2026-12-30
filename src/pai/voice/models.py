"""Wire protocol of the realtime voice WebSocket (`/voice/stream`) — typed, no raw dicts.

Frames
  client → server   BINARY : raw PCM16LE mono at `input_sample_rate` (20–100 ms per frame)
                    TEXT   : one JSON object per frame, discriminated by `type` (ClientMessage)
  server → client   BINARY : raw PCM16LE mono at `output_sample_rate`, only between
                             `assistant.audio.start` and `assistant.audio.end`
                    TEXT   : one JSON object per frame, discriminated by `type` (ServerEvent)

Interruption: when the user speaks over the assistant (or sends `response.cancel`) the
server stops, sends `assistant.interrupted` and the client MUST drop any audio it has
queued but not yet played.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from pai.voice.vad_presets import VadPause, VadSensitivity


class VoiceState(StrEnum):
    IDLE = "idle"  # connected, nobody talking
    LISTENING = "listening"  # user is speaking
    THINKING = "thinking"  # transcript sent to the assistant, no audio yet
    SPEAKING = "speaking"  # assistant audio is being streamed


class SpeechPlace(StrEnum):
    """Where speech is recognized or spoken: here (audio is streamed) or on the user's device (text is)."""

    SERVER = "server"
    DEVICE = "device"


class InterruptReason(StrEnum):
    BARGE_IN = "barge_in"
    CANCEL = "cancel"
    NEW_INPUT = "new_input"


# ------------------------------- client → server -----------------------------


class _Msg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClientInfo(BaseModel):
    name: str = "unknown"
    version: str = "0"


class SessionStart(_Msg):
    type: Literal["session.start"] = "session.start"
    session_id: str | None = None  # chat session to continue (history + memory)
    device_id: str | None = None
    language: str | None = None
    voice: str | None = None
    input_sample_rate: int | None = None
    vad_sensitivity: VadSensitivity | None = None  # low | normal | high (this user's choice for the session)
    vad_pause: VadPause | None = None  # quick | normal | relaxed
    spoken_status: bool | None = None  # say each tool step aloud ("Searching the web"); None = the server's default
    client: ClientInfo = Field(default_factory=ClientInfo)


class SessionUpdate(_Msg):
    type: Literal["session.update"] = "session.update"
    language: str | None = None
    voice: str | None = None
    vad_sensitivity: VadSensitivity | None = None
    vad_pause: VadPause | None = None
    spoken_status: bool | None = None
    listening: SpeechPlace | None = None  # `device`: the client sends `input.speech`, no microphone audio
    speaking: SpeechPlace | None = None  # `device`: the client gets `assistant.speak` and makes the sound itself


class InputSpeech(_Msg):
    """Something the user SAID, turned into text on their device. Treated like our own transcript: echo is dropped,
    `transcript.final` follows, and it can no more approve an action than any other spoken words (Origin.VOICE)."""

    type: Literal["input.speech"] = "input.speech"
    text: str = Field(min_length=1, max_length=4000)
    speech_ms: int = Field(default=0, ge=0, le=600_000)  # how long the user talked
    finalize_ms: int = Field(default=0, ge=0, le=60_000)  # end of speech -> this message


class OutputProgress(_Msg):
    """How far the device is in speaking a reply (`assistant.speak`): only what was heard counts as said."""

    type: Literal["output.progress"] = "output.progress"
    response_id: str = Field(max_length=64)
    begun: int = Field(ge=0, le=10_000)  # segments that started to play
    done: bool = False  # everything up to `assistant.speak.end` was played


class InputText(_Msg):
    """A typed message inside the voice session (answered with voice too)."""

    type: Literal["input.text"] = "input.text"
    text: str = Field(min_length=1, max_length=4000)


class ResponseCancel(_Msg):
    """Manual interrupt (e.g. the user taps the orb)."""

    type: Literal["response.cancel"] = "response.cancel"


class Ping(_Msg):
    type: Literal["ping"] = "ping"
    id: str | None = None


class SessionEnd(_Msg):
    type: Literal["session.end"] = "session.end"


ClientMessage = Annotated[
    SessionStart | SessionUpdate | InputText | InputSpeech | OutputProgress | ResponseCancel | Ping | SessionEnd,
    Field(discriminator="type"),
]
client_message_adapter: TypeAdapter[Any] = TypeAdapter(ClientMessage)


# ------------------------------- server → client -----------------------------


class Limits(BaseModel):
    max_utterance_seconds: float
    idle_timeout_seconds: float
    max_session_seconds: float


class Capabilities(BaseModel):
    stt: str
    tts: str
    partial_transcripts: bool
    barge_in: bool
    device_listening: bool = True  # this server takes `input.speech`; older ones do not send the field
    device_speaking: bool = True  # this server can send `assistant.speak` instead of audio


class SessionReady(_Msg):
    type: Literal["session.ready"] = "session.ready"
    voice_session_id: str
    chat_session_id: str
    input_sample_rate: int
    output_sample_rate: int
    output_format: Literal["pcm_s16le"] = "pcm_s16le"
    limits: Limits
    capabilities: Capabilities


class StateChanged(_Msg):
    type: Literal["state"] = "state"
    state: VoiceState
    turn_id: str | None = None


class SpeechStarted(_Msg):
    type: Literal["speech.started"] = "speech.started"
    turn_id: str


class SpeechStopped(_Msg):
    type: Literal["speech.stopped"] = "speech.stopped"
    turn_id: str


class TranscriptPartial(_Msg):
    type: Literal["transcript.partial"] = "transcript.partial"
    turn_id: str
    text: str


class TranscriptFinal(_Msg):
    type: Literal["transcript.final"] = "transcript.final"
    turn_id: str
    text: str


class AssistantStatus(_Msg):
    """Progress while the assistant plans / runs tools (from chat.status events)."""

    type: Literal["assistant.status"] = "assistant.status"
    turn_id: str
    stage: str
    message: str = ""


class ApprovalRequested(_Msg):
    """A step of this voice conversation needs the user's approval. The page shows its approval dialog and the
    answer is a click on the page (the tasks API): nothing the user SAYS can approve it (Origin.VOICE). Carries only
    the server's masked summary, never the raw parameters."""

    type: Literal["approval.requested"] = "approval.requested"
    task_id: str
    capability: str = ""
    reason: str = ""
    confirmation: dict[str, Any] | None = None


class ApprovalResolved(_Msg):
    """The prompt was answered (here or on another device): the page closes its dialog."""

    type: Literal["approval.resolved"] = "approval.resolved"
    task_id: str
    outcome: str = ""  # approved | denied


class AssistantTextDelta(_Msg):
    type: Literal["assistant.text.delta"] = "assistant.text.delta"
    turn_id: str
    response_id: str
    delta: str


class AssistantTextDone(_Msg):
    type: Literal["assistant.text.done"] = "assistant.text.done"
    turn_id: str
    response_id: str
    text: str


class AssistantAudioStart(_Msg):
    type: Literal["assistant.audio.start"] = "assistant.audio.start"
    response_id: str
    sample_rate: int
    format: Literal["pcm_s16le"] = "pcm_s16le"


class AssistantAudioEnd(_Msg):
    type: Literal["assistant.audio.end"] = "assistant.audio.end"
    response_id: str


class AssistantSpeak(_Msg):
    """A piece of the reply for the device to speak, in order (`speaking: device`; no audio frames follow)."""

    type: Literal["assistant.speak"] = "assistant.speak"
    response_id: str
    segment: int  # 0, 1, 2...
    text: str


class AssistantSpeakEnd(_Msg):
    """No more pieces; the client answers `output.progress` with `done` when the last one was played."""

    type: Literal["assistant.speak.end"] = "assistant.speak.end"
    response_id: str


class AssistantInterrupted(_Msg):
    type: Literal["assistant.interrupted"] = "assistant.interrupted"
    response_id: str | None = None
    reason: InterruptReason
    spoken_text: str = ""  # what had actually been sent to be spoken


class ErrorEvent(_Msg):
    type: Literal["error"] = "error"
    code: str
    message: str
    fatal: bool = False


class Pong(_Msg):
    type: Literal["pong"] = "pong"
    id: str | None = None


class SessionEnded(_Msg):
    type: Literal["session.ended"] = "session.ended"
    reason: str


ServerEvent = (
    SessionReady
    | StateChanged
    | SpeechStarted
    | SpeechStopped
    | TranscriptPartial
    | TranscriptFinal
    | AssistantStatus
    | ApprovalRequested
    | ApprovalResolved
    | AssistantTextDelta
    | AssistantTextDone
    | AssistantAudioStart
    | AssistantAudioEnd
    | AssistantSpeak
    | AssistantSpeakEnd
    | AssistantInterrupted
    | ErrorEvent
    | Pong
    | SessionEnded
)

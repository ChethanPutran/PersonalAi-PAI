"""Settings for realtime voice (the ``voice:`` section): speech-to-text and text-to-speech providers, voice activity
detection and limits.
"""

from enum import StrEnum

from pydantic import BaseModel, Field, JsonValue, field_validator

from pai.config.models.moonshine_catalog import moonshine_model_choices
from pai.config.models.provider_order import (
    DEFAULT_COOLDOWN_SECONDS,
    MAX_COOLDOWN_SECONDS,
    MIN_COOLDOWN_SECONDS,
    check_auto_order,
    order_field_schema,
    provider_field_schema,
)
from pai.config.models.voice_catalog import (
    espeak_voice_choices,
    kokoro_model_choices,
    kokoro_voice_choices,
    language_choices,
    openai_voice_choices,
    piper_voice_choices,
    whisper_model_choices,
)


class STTProviderName(StrEnum):
    AUTO = "auto"  # auto_order with failover; without auto_order: OpenAI if an API key is available, else Vosk
    OPENAI_REALTIME = "openai_realtime"  # streaming transcription over WebSocket (partials)
    OPENAI_BATCH = "openai_batch"  # one request per utterance (no partials)
    AIROUTER = "airouter"  # AIRouter /audio/transcriptions, one request per utterance (no partials)
    VOSK = "vosk"  # FREE, offline, streaming with partials (CPU)
    MOONSHINE = "moonshine"  # FREE, offline, streaming with partials (CPU)
    WHISPER_SERVER = "whisper_server"  # self-hosted Whisper (pai-whisper container, GPU), one request per utterance
    FAKE = "fake"  # tests / demos


class TTSProviderName(StrEnum):
    AUTO = "auto"  # auto_order with failover; without auto_order: OpenAI if a key is available, else Piper, else espeak
    OPENAI = "openai"  # streaming PCM over HTTP
    AIROUTER = "airouter"  # AIRouter /audio/speech (whole clip per sentence, WAV)
    KOKORO = "kokoro"  # FREE, natural neural voice from a self-hosted speech server (pai-whisper container, GPU)
    PIPER = "piper"  # FREE, offline, natural neural voice (CPU)
    ESPEAK = "espeak"  # FREE, offline, robotic but tiny (espeak binary)
    FAKE = "fake"


class VADConfig(BaseModel):
    frame_ms: int = Field(default=20, ge=10, le=30)
    # Speech starts when energy stays above the adaptive threshold this long...
    min_speech_ms: int = Field(default=120, ge=20)
    # ...and ends after this much trailing silence (the turn is then sent to the assistant).
    end_silence_ms: int = Field(default=700, ge=200)
    pre_roll_ms: int = Field(default=300, ge=0)  # audio kept from just before speech start
    energy_threshold: float = Field(default=0.025, gt=0)  # RMS (0..1) floor; adapts upward to noise
    noise_margin: float = Field(default=4.0, gt=1.0)  # speech must be this many × the noise floor
    # A loud frame only counts as voice when this share of its energy is in the speech band (about
    # 200-3400 Hz): rejects low hum, fans, desk thumps and hiss. 0 turns the check off.
    speech_band_ratio: float = Field(default=0.5, ge=0.0, le=1.0)
    # An utterance with less VOICED time than this is noise (a click, a cough) and is never sent to STT.
    min_utterance_ms: int = Field(default=300, ge=0)


class VoiceLimits(BaseModel):
    max_utterance_seconds: float = Field(default=30.0, gt=0.5)  # force end-of-speech
    idle_timeout_seconds: float = Field(default=120.0, gt=0.1)  # no audio at all
    max_session_seconds: float = Field(default=3600.0, gt=10)
    max_sessions_per_user: int = Field(default=2, ge=1)
    max_frame_bytes: int = Field(default=65536, ge=1024)


def _when(path: str, *providers: str) -> list[JsonValue]:
    """Settings editor hint (`x-visible-when`): show this section only while `path` holds one of `providers`."""
    return [{"path": path, "in": list(providers)}]


_STT_PROVIDER = "voice.speech_to_text.provider"
_TTS_PROVIDER = "voice.text_to_speech.provider"
#: provider families of the two voice sides (PAI-BIP-010): the readiness badges and the admin providers view
STT_FAMILY = "voice.speech_to_text"
TTS_FAMILY = "voice.text_to_speech"
DEFAULT_AUTO_ATTEMPT_TIMEOUT_SECONDS = 10.0
MAX_AUTO_ATTEMPT_TIMEOUT_SECONDS = 60.0


# ----------------------------------------------------------------------------- speech-to-text engines


class OpenAISTTConfig(BaseModel):
    """OpenAI transcription (`openai_realtime` streams with live captions, `openai_batch` is one request per utterance)."""

    api_base: str = "https://api.openai.com/v1"
    api_key: str | None = Field(default=None, repr=False)  # else the OPENAI_API_KEY environment variable
    model: str = "gpt-4o-transcribe"


class AIRouterSTTConfig(BaseModel):
    """AIRouter transcription (https://www.airouter.in): one request per utterance, so no live captions. List the model
    ids with GET {api_base}/models?type=transcription."""

    api_base: str = "https://api.airouter.in/v1"
    api_key: str | None = Field(
        default=None, repr=False
    )  # else AIROUTER_API_KEY, else the LLM key when the LLM provider is airouter
    model: str | None = None  # required when this provider is chosen
    # USD per minute of audio, recorded in the usage tracker; null = taken from models.yaml (speech.stt per_minute_cost)
    cost_per_minute_usd: float | None = Field(default=None, ge=0)
    timeout_seconds: float = Field(default=30.0, gt=1)


class WhisperServerConfig(BaseModel):
    """A self-hosted, OpenAI-compatible Whisper server (the `pai-whisper` compose service). The final text is one request
    per utterance; live captions come from re-transcribing the audio so far every `partial_interval_seconds`. Free: no
    per-minute cost is recorded. The server does NOT download its model by itself: install it once (design_docs/10_llm_and_voice/voice_pipeline.md)."""

    api_base: str = "http://pai-whisper:8000/v1"
    model: str = Field(
        default="Systran/faster-whisper-large-v3", json_schema_extra={"x-choices": whisper_model_choices()}
    )
    api_key: str | None = Field(default=None, repr=False)  # only if the server was started with one
    timeout_seconds: float = Field(default=30.0, gt=1)
    partial_interval_seconds: float = Field(default=1.5, ge=0)  # live caption cadence while the user talks; 0 = off


class VoskConfig(BaseModel):
    """Vosk: free, offline, streaming speech-to-text with live captions (CPU). Models download on first use."""

    model: str = "vosk-model-small-en-us-0.15"  # large: vosk-model-en-us-0.22 (1.8 GB); other languages: https://alphacephei.com/vosk/models


class MoonshineConfig(BaseModel):
    """Moonshine: free, offline, streaming speech-to-text with live captions (CPU). The model downloads on first use."""

    model: str = Field(
        default="medium-streaming-en",
        description="A model knows one language. There is none for Hindi or Kannada: use whisper_server for those.",
        json_schema_extra={"x-choices": moonshine_model_choices()},
    )


class SpeechToTextConfig(BaseModel):
    """What turns the user's speech into text. Choose the engine, then fill in ONLY its section (the others are ignored)."""

    provider: STTProviderName = Field(
        default=STTProviderName.AUTO,
        description="auto with auto_order = try those engines in order, failing over when one cannot start; auto "
        "without auto_order = OpenAI when a key is available, otherwise Vosk. vosk, moonshine and whisper_server "
        "are free; openai_* and airouter are paid services.",
        json_schema_extra=provider_field_schema(STT_FAMILY),
    )
    auto_order: list[STTProviderName] | None = Field(
        default=None,
        description="Only with provider: auto. Engines tried in this order when an utterance starts (the next one "
        "when an engine cannot open its stream). Unset = the old auto choice (OpenAI if a key, else Vosk). Only the "
        "engines listed are ever used or built.",
        json_schema_extra=order_field_schema(STT_FAMILY, [p.value for p in STTProviderName if p.value != "auto"]),
    )

    _check_order = field_validator("auto_order")(check_auto_order)
    openai: OpenAISTTConfig = Field(
        default_factory=OpenAISTTConfig,
        json_schema_extra={
            "x-label": "OpenAI",
            "x-visible-when": _when(_STT_PROVIDER, "openai_realtime", "openai_batch"),
        },
    )
    airouter: AIRouterSTTConfig = Field(
        default_factory=AIRouterSTTConfig,
        json_schema_extra={"x-label": "AIRouter", "x-visible-when": _when(_STT_PROVIDER, "airouter")},
    )
    whisper: WhisperServerConfig = Field(
        default_factory=WhisperServerConfig,
        json_schema_extra={
            "x-label": "Whisper server (your GPU)",
            "x-visible-when": _when(_STT_PROVIDER, "whisper_server"),
        },
    )
    moonshine: MoonshineConfig = Field(
        default_factory=MoonshineConfig,
        json_schema_extra={"x-label": "Moonshine (free, offline)", "x-visible-when": _when(_STT_PROVIDER, "moonshine")},
    )
    vosk: VoskConfig = Field(
        default_factory=VoskConfig,
        json_schema_extra={"x-label": "Vosk (free, offline)", "x-visible-when": _when(_STT_PROVIDER, "vosk")},
    )


# ----------------------------------------------------------------------------- text-to-speech engines


class OpenAITTSConfig(BaseModel):
    """OpenAI speech: streams audio while the reply is still being written."""

    api_base: str = "https://api.openai.com/v1"
    api_key: str | None = Field(default=None, repr=False)  # else the OPENAI_API_KEY environment variable
    model: str = "gpt-4o-mini-tts"
    voice: str = Field(default="alloy", json_schema_extra={"x-choices": openai_voice_choices()})


class AIRouterTTSConfig(BaseModel):
    """AIRouter speech (https://www.airouter.in): a whole clip per sentence. List the model ids with
    GET {api_base}/models?type=speech."""

    api_base: str = "https://api.airouter.in/v1"
    api_key: str | None = Field(
        default=None, repr=False
    )  # else AIROUTER_API_KEY, else the LLM key when the LLM provider is airouter
    model: str | None = None  # required when this provider is chosen
    voice: str | None = None  # provider-specific voice name; null = the model's default
    speed: float | None = Field(default=None, gt=0)  # null = the model's default
    # USD per 1000 characters, recorded in the usage tracker; null = taken from models.yaml (speech.tts per_1k_chars_cost)
    cost_per_1k_chars_usd: float | None = Field(default=None, ge=0)
    timeout_seconds: float = Field(default=30.0, gt=1)


class KokoroConfig(BaseModel):
    """Kokoro: free, very natural neural voice from a self-hosted, OpenAI-compatible speech server (the `pai-whisper`
    compose service, which also does Whisper). Saving this in Settings installs the model on the server (about 350 MB)."""

    api_base: str = "http://pai-whisper:8000/v1"
    model: str = Field(
        default="speaches-ai/Kokoro-82M-v1.0-ONNX", json_schema_extra={"x-choices": kokoro_model_choices()}
    )
    voice: str = Field(
        default="af_heart",
        description="Each voice speaks one language: pick one that matches the language of the replies.",
        json_schema_extra={"x-choices": kokoro_voice_choices(), "x-preview": "tts"},
    )
    speed: float = Field(default=1.0, ge=0.5, le=2.0)  # the range Kokoro accepts
    api_key: str | None = Field(default=None, repr=False)  # only if the server was started with one
    timeout_seconds: float = Field(default=30.0, gt=1)


class PiperConfig(BaseModel):
    """Piper: free, offline, natural neural voice (CPU). The voice downloads on first use."""

    voice: str = Field(
        default="en_US-lessac-medium", json_schema_extra={"x-choices": piper_voice_choices(), "x-preview": "tts"}
    )  # any name from huggingface.co/rhasspy/piper-voices
    max_loaded_voices: int = Field(
        default=3,
        ge=0,
        le=8,
        description="Other voices kept loaded at once for users who chose their own (about 100 MB of memory each); the least recently used is unloaded.",
    )


class EspeakConfig(BaseModel):
    """eSpeak: free, offline, tiny and robotic (needs the espeak program, installed in the backend image)."""

    voice: str = Field(
        default="en", json_schema_extra={"x-choices": espeak_voice_choices()}
    )  # an espeak voice, e.g. en+m3 (male) or en+f3 (female)


class TextToSpeechConfig(BaseModel):
    """What speaks the assistant's reply. Choose the engine, then fill in ONLY its section (the others are ignored)."""

    provider: TTSProviderName = Field(
        default=TTSProviderName.AUTO,
        description="auto with auto_order = try those engines in order, failing over when one fails before its first "
        "audio; auto without auto_order = OpenAI when a key is available, otherwise Piper, otherwise eSpeak. kokoro, "
        "piper and espeak are free; openai and airouter are paid services.",
        json_schema_extra=provider_field_schema(TTS_FAMILY),
    )
    auto_order: list[TTSProviderName] | None = Field(
        default=None,
        description="Only with provider: auto. Engines tried in this order for each sentence (the next one only when "
        "an engine fails BEFORE its first audio). The user's chosen voice goes to the first engine; a fallback "
        "speaks with its own default voice. Unset = the old auto choice. Only the engines listed are ever used.",
        json_schema_extra=order_field_schema(TTS_FAMILY, [p.value for p in TTSProviderName if p.value != "auto"]),
    )

    _check_order = field_validator("auto_order")(check_auto_order)
    openai: OpenAITTSConfig = Field(
        default_factory=OpenAITTSConfig,
        json_schema_extra={"x-label": "OpenAI", "x-visible-when": _when(_TTS_PROVIDER, "openai")},
    )
    airouter: AIRouterTTSConfig = Field(
        default_factory=AIRouterTTSConfig,
        json_schema_extra={"x-label": "AIRouter", "x-visible-when": _when(_TTS_PROVIDER, "airouter")},
    )
    kokoro: KokoroConfig = Field(
        default_factory=KokoroConfig,
        json_schema_extra={
            "x-label": "Kokoro (free, your speech server)",
            "x-visible-when": _when(_TTS_PROVIDER, "kokoro"),
        },
    )
    piper: PiperConfig = Field(
        default_factory=PiperConfig,
        json_schema_extra={"x-label": "Piper (free, offline)", "x-visible-when": _when(_TTS_PROVIDER, "piper")},
    )
    espeak: EspeakConfig = Field(
        default_factory=EspeakConfig,
        json_schema_extra={"x-label": "eSpeak (free, robotic)", "x-visible-when": _when(_TTS_PROVIDER, "espeak")},
    )
    user_can_choose_voice: bool = Field(
        default=True,
        description="Let each user pick their own voice from the list (user Settings page). Off = everyone hears the voice set below.",
        json_schema_extra={"x-visible-when": _when(_TTS_PROVIDER, "kokoro", "piper", "espeak", "openai")},
    )


class LocalModelsConfig(BaseModel):
    """Where the free offline engines (Vosk, Moonshine, Piper) keep their downloaded models."""

    directory: str = "./data/voice_models"
    auto_download: bool = True  # fetch a missing model on first use (false = never download)


class WakeWordConfig(BaseModel):
    """Wake words (on-device detection with openWakeWord; see pai/voice/wake_words.py)."""

    enabled: bool = True  # offer wake words in the apps
    custom_dir: str = "./data/wake_words"  # trained custom models: <id>.onnx / <id>.tflite (put there by an admin)
    requests_file: str = "./data/wake_word_requests.json"
    max_open_requests_per_user: int = Field(default=3, ge=1, le=20)


class VoiceConfig(BaseModel):
    """Realtime voice interaction (see pai/voice)."""

    enabled: bool = True
    language: str | None = Field(
        default=None,
        description="Language you speak. Not set = detect it.",
        json_schema_extra={"x-choices": language_choices()},
    )
    speech_to_text: SpeechToTextConfig = Field(
        default_factory=SpeechToTextConfig, json_schema_extra={"x-label": "Speech-to-text (listening)"}
    )
    text_to_speech: TextToSpeechConfig = Field(
        default_factory=TextToSpeechConfig, json_schema_extra={"x-label": "Text-to-speech (the assistant's voice)"}
    )
    local_models: LocalModelsConfig = Field(
        default_factory=LocalModelsConfig,
        json_schema_extra={
            "x-label": "Offline models (Vosk, Moonshine, Piper)",
            "x-visible-when": [
                {"path": _STT_PROVIDER, "in": ["vosk", "moonshine", "auto"]},
                {"path": _TTS_PROVIDER, "in": ["piper", "auto"]},
            ],
        },
    )

    # Auto mode (an auto_order set on a side): how long one engine may take to open its stream / produce its first
    # audio before the next is tried, and how long an engine that keeps failing (or answered 429) is skipped.
    auto_attempt_timeout_seconds: float = Field(
        default=DEFAULT_AUTO_ATTEMPT_TIMEOUT_SECONDS, gt=0, le=MAX_AUTO_ATTEMPT_TIMEOUT_SECONDS
    )
    auto_cooldown_seconds: float = Field(
        default=DEFAULT_COOLDOWN_SECONDS, ge=MIN_COOLDOWN_SECONDS, le=MAX_COOLDOWN_SECONDS
    )

    input_sample_rate: int = 16000  # what clients send (PCM16 mono)
    output_sample_rate: int = 24000  # what the server sends back (PCM16 mono)

    vad: VADConfig = Field(default_factory=VADConfig)
    limits: VoiceLimits = Field(default_factory=VoiceLimits)

    # Barge-in: speech this long while the assistant is talking interrupts it.
    barge_in: bool = True
    barge_in_min_speech_ms: int = Field(default=400, ge=60)
    # Spoken filler when a turn needs tools and takes long ("One moment…"); empty = none.
    thinking_filler: str = ""
    thinking_filler_after_seconds: float = 2.5
    # Say each tool step aloud while the assistant works ("Searching the web"). Off by default; a client can turn it on
    # for its own session (`spoken_status` in session.start / session.update). The steps always show as text.
    spoken_status: bool = False
    # With the steps spoken: an approval nobody has answered for this long is mentioned aloud (again after twice as long,
    # three times in all). 0 = never. It only reminds: approving stays a tap on the screen.
    approval_reminder_seconds: float = Field(default=10.0, ge=0, le=300)
    approval_reminder_text: str = Field(
        default="I need your approval to go on. Please check your screen.", min_length=1, max_length=200
    )
    # First speakable chunk is released early (low latency) once it has this many characters.
    first_chunk_min_chars: int = Field(default=24, ge=8)
    # Segments synthesized at the same time while an earlier one is playing (playback stays in order).
    # A remote TTS takes seconds per request, so 1 means an audible gap at every sentence.
    tts_prefetch: int = Field(default=2, ge=1, le=4)

    wake_word: WakeWordConfig = Field(default_factory=WakeWordConfig)

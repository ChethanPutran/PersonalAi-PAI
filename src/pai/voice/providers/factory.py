"""Build STT/TTS providers from VoiceConfig.

Providers are looked up in a registry keyed by the config value, so choosing one is a config
change (`voice.speech_to_text.provider` / `voice.text_to_speech.provider`) and adding another engine is one `register_*` call:

    from pai.voice.providers.factory import register_stt
    register_stt("my_engine", lambda cfg: MySTT(...))   # then: voice.speech_to_text.provider: my_engine

"auto" picks OpenAI when an API key is available, otherwise the free local engines.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from pai.config.models.voice import (
    AIRouterSTTConfig,
    AIRouterTTSConfig,
    STTProviderName,
    TTSProviderName,
    VoiceConfig,
)
from pai.voice.protocols import STTProvider, TTSProvider
from pai.voice.providers.airouter import AIRouterSTT, AIRouterTTS
from pai.voice.providers.errors import VoiceConfigurationError
from pai.voice.providers.espeak_tts import EspeakTTS
from pai.voice.providers.fake import FakeSTT, FakeTTS
from pai.voice.providers.openai_stt import OpenAIBatchSTT, OpenAIRealtimeSTT
from pai.voice.providers.openai_tts import OpenAITTS

if TYPE_CHECKING:
    from pai.llm.cost import CostTracker

STTFactory = Callable[[VoiceConfig], STTProvider]
TTSFactory = Callable[[VoiceConfig], TTSProvider]
_STT: dict[str, STTFactory] = {}
_TTS: dict[str, TTSFactory] = {}


def _key(name: str | STTProviderName | TTSProviderName) -> str:
    return (name.value if hasattr(name, "value") else str(name)).strip().lower()


def register_stt(name: str, factory: STTFactory) -> None:
    _STT[_key(name)] = factory


def register_tts(name: str, factory: TTSFactory) -> None:
    _TTS[_key(name)] = factory


def resolve_api_key(config: VoiceConfig, *, tts: bool = False) -> str | None:
    """The OpenAI key for speech-to-text (or text-to-speech with ``tts=True``): its own setting, else OPENAI_API_KEY."""
    own = config.text_to_speech.openai.api_key if tts else config.speech_to_text.openai.api_key
    return own or os.environ.get("OPENAI_API_KEY") or None


def _require_key(config: VoiceConfig, what: str, *, tts: bool = False) -> str:
    key = resolve_api_key(config, tts=tts)
    if not key:
        side = "text_to_speech" if tts else "speech_to_text"
        raise VoiceConfigurationError(
            f"{what} needs an OpenAI API key: set voice.{side}.openai.api_key in the config or the "
            "OPENAI_API_KEY environment variable, or choose a free engine "
            "(voice.speech_to_text.provider: vosk, voice.text_to_speech.provider: piper | espeak)."
        )
    return key


def _airouter_settings(a: AIRouterSTTConfig | AIRouterTTSConfig, *, what: str, side: str) -> tuple[str, str]:
    """(api_key, model) for AIRouter speech; everything comes from `voice.<side>.airouter` (never hardcoded)."""
    key = a.api_key or os.environ.get("AIROUTER_API_KEY")
    if not key:
        raise VoiceConfigurationError(
            f"{what} needs an AIRouter key: set voice.{side}.airouter.api_key, the AIROUTER_API_KEY environment "
            "variable, or use airouter as the LLM provider (its key is reused)."
        )
    if not a.model:
        raise VoiceConfigurationError(
            f"{what}: set voice.{side}.airouter.model in the config "
            "(list: GET https://api.airouter.in/v1/models?type=transcription | speech)."
        )
    return key, a.model


def _airouter_stt(
    c: VoiceConfig, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> STTProvider:
    a = c.speech_to_text.airouter
    key, model = _airouter_settings(a, what="AIRouter STT", side="speech_to_text")
    return AIRouterSTT(
        api_key=key,
        api_base=a.api_base,
        model=model,
        timeout=a.timeout_seconds,
        client=client,
        cost_tracker=cost_tracker,
        cost_per_minute_usd=a.cost_per_minute_usd,
    )


def _airouter_tts(
    c: VoiceConfig, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> TTSProvider:
    a = c.text_to_speech.airouter
    key, model = _airouter_settings(a, what="AIRouter TTS", side="text_to_speech")
    return AIRouterTTS(
        api_key=key,
        api_base=a.api_base,
        model=model,
        voice=a.voice,
        speed=a.speed,
        sample_rate=c.output_sample_rate,
        timeout=a.timeout_seconds,
        client=client,
        cost_tracker=cost_tracker,
        cost_per_1k_chars_usd=a.cost_per_1k_chars_usd,
    )


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


# ------------------------------------------------------------------ builders


def _openai_realtime_stt(c: VoiceConfig) -> STTProvider:
    o = c.speech_to_text.openai
    return OpenAIRealtimeSTT(api_key=_require_key(c, "Realtime STT"), api_base=o.api_base, model=o.model)


def _openai_batch_stt(c: VoiceConfig) -> STTProvider:
    o = c.speech_to_text.openai
    return OpenAIBatchSTT(api_key=_require_key(c, "Batch STT"), api_base=o.api_base, model=o.model, client=None)


def _whisper_server_stt(c: VoiceConfig) -> STTProvider:
    """Self-hosted OpenAI-compatible Whisper (pai-whisper). No key needed unless the server demands one."""
    w = c.speech_to_text.whisper
    return OpenAIBatchSTT(
        api_key=w.api_key or "none",
        api_base=w.api_base,
        model=w.model,
        timeout=w.timeout_seconds,
        partial_interval=w.partial_interval_seconds,
        client=None,
    )


def _vosk_stt(c: VoiceConfig) -> STTProvider:
    from pai.voice.providers.local_models import ensure_vosk_model
    from pai.voice.providers.vosk_stt import VoskSTT

    return VoskSTT(
        ensure_vosk_model(c.local_models.directory, c.speech_to_text.vosk.model, download=c.local_models.auto_download)
    )


def _auto_stt(c: VoiceConfig) -> STTProvider:
    if resolve_api_key(c):
        return _openai_realtime_stt(c)
    if _has("vosk"):
        return _vosk_stt(c)
    raise VoiceConfigurationError(
        "No speech-to-text available: set OPENAI_API_KEY, or install the free engine "
        "(pip install vosk) and set voice.speech_to_text.provider: vosk."
    )


def _openai_tts(c: VoiceConfig) -> TTSProvider:
    o = c.text_to_speech.openai
    return OpenAITTS(
        api_key=_require_key(c, "OpenAI TTS", tts=True),
        api_base=o.api_base,
        model=o.model,
        default_voice=o.voice,
        sample_rate=c.output_sample_rate,
        client=None,
    )


def _piper_tts(c: VoiceConfig) -> TTSProvider:
    from pai.config.models.voice_catalog import piper_voice_choices
    from pai.voice.providers.local_models import ensure_piper_voice
    from pai.voice.providers.piper_tts import PiperTTS

    t = c.text_to_speech
    return PiperTTS(
        ensure_piper_voice(c.local_models.directory, t.piper.voice, download=c.local_models.auto_download),
        sample_rate=c.output_sample_rate,
        voices_dir=Path(c.local_models.directory),
        allowed_voices=[v["value"] for v in piper_voice_choices()] if t.user_can_choose_voice else (),
        auto_download=c.local_models.auto_download,
        max_loaded=t.piper.max_loaded_voices,
    )


def _espeak_tts(c: VoiceConfig) -> TTSProvider:
    if not EspeakTTS.available():
        raise VoiceConfigurationError("TTS provider 'espeak' selected but the espeak binary is not installed")
    return EspeakTTS(sample_rate=c.output_sample_rate, default_voice=c.text_to_speech.espeak.voice)


def _auto_tts(c: VoiceConfig) -> TTSProvider:
    if resolve_api_key(c, tts=True):
        return _openai_tts(c)
    if _has("piper"):
        return _piper_tts(c)
    if EspeakTTS.available():
        return _espeak_tts(c)
    raise VoiceConfigurationError(
        "No text-to-speech available: set OPENAI_API_KEY, or install a free engine "
        "(pip install piper-tts, or the espeak package)."
    )


for _n, _f in {
    "auto": _auto_stt,
    "openai_realtime": _openai_realtime_stt,
    "openai_batch": _openai_batch_stt,
    "airouter": _airouter_stt,
    "vosk": _vosk_stt,
    "whisper_server": _whisper_server_stt,
    "fake": lambda c: FakeSTT(),
}.items():
    register_stt(_n, _f)
for _tts_name, _tts_factory in {
    "auto": _auto_tts,
    "openai": _openai_tts,
    "airouter": _airouter_tts,
    "piper": _piper_tts,
    "espeak": _espeak_tts,
    "fake": lambda c: FakeTTS(sample_rate=c.output_sample_rate),
}.items():
    register_tts(_tts_name, _tts_factory)


def create_stt(
    config: VoiceConfig, *, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> STTProvider:
    name = _key(config.speech_to_text.provider)
    if name == "openai_batch" and client is not None:  # tests inject a mock transport
        o = config.speech_to_text.openai
        return OpenAIBatchSTT(
            api_key=_require_key(config, "Batch STT"), api_base=o.api_base, model=o.model, client=client
        )
    if name == "airouter":
        return _airouter_stt(config, client, cost_tracker)
    try:
        return _STT[name](config)
    except KeyError:
        raise VoiceConfigurationError(f"unknown STT provider {name!r} (known: {sorted(_STT)})") from None


def create_tts(
    config: VoiceConfig, *, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> TTSProvider:
    name = _key(config.text_to_speech.provider)
    if name == "openai" and client is not None:
        o = config.text_to_speech.openai
        return OpenAITTS(
            api_key=_require_key(config, "OpenAI TTS", tts=True),
            api_base=o.api_base,
            model=o.model,
            default_voice=o.voice,
            sample_rate=config.output_sample_rate,
            client=client,
        )
    if name == "airouter":
        return _airouter_tts(config, client, cost_tracker)
    try:
        return _TTS[name](config)
    except KeyError:
        raise VoiceConfigurationError(f"unknown TTS provider {name!r} (known: {sorted(_TTS)})") from None

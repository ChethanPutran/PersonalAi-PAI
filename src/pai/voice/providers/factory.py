"""Build STT/TTS providers from VoiceConfig.

Providers are looked up in a registry keyed by the config value, so choosing one is a config
change (`voice.speech_to_text.provider` / `voice.text_to_speech.provider`) and adding another engine is one `register_*` call:

    from pai.voice.providers.factory import register_stt
    register_stt("my_engine", lambda cfg: MySTT(...))   # then: voice.speech_to_text.provider: my_engine

"auto" without ``auto_order`` picks OpenAI when an API key is available, otherwise the free local engines. "auto" WITH an
``auto_order`` builds every engine listed (and only those) and returns a failover wrapper (`ChainSTT` / `ChainTTS`,
PAI-BIP-010 phase D); an engine that cannot be built is kept with its reason, so the admin sees why it is skipped.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from loguru import logger

from pai.config.models.voice import (
    STT_FAMILY,
    TTS_FAMILY,
    AIRouterSTTConfig,
    AIRouterTTSConfig,
    STTProviderName,
    TTSProviderName,
    VoiceConfig,
)
from pai.voice.protocols import STTProvider, TTSProvider
from pai.voice.providers.airouter import AIRouterSTT, AIRouterTTS
from pai.voice.providers.chain import ChainSTT, ChainTTS, STTEngine, TTSEngine, stt_engine, tts_engine
from pai.voice.providers.errors import (
    VoiceConfigurationError,
    VoiceKeyMissingError,
    VoiceModelPending,
    VoiceProviderError,
)
from pai.voice.providers.espeak_tts import EspeakTTS
from pai.voice.providers.fake import FakeSTT, FakeTTS
from pai.voice.providers.kokoro_tts import NO_API_KEY, KokoroTTS
from pai.voice.providers.openai_stt import OpenAIBatchSTT, OpenAIRealtimeSTT
from pai.voice.providers.openai_tts import OpenAITTS
from pai_providers import ProviderChain

if TYPE_CHECKING:
    from pai.llm.cost import CostTracker

STTFactory = Callable[[VoiceConfig], STTProvider]
TTSFactory = Callable[[VoiceConfig], TTSProvider]
OPENAI_KEY_ENV = "OPENAI_API_KEY"
AIROUTER_KEY_ENV = "AIROUTER_API_KEY"
#: what building one engine of an auto order may raise besides a configuration error (a missing package or program)
_ENGINE_BUILD_ERRORS = (VoiceConfigurationError, ImportError, OSError)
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
    return own or os.environ.get(OPENAI_KEY_ENV) or None


def _require_key(config: VoiceConfig, what: str, *, tts: bool = False) -> str:
    key = resolve_api_key(config, tts=tts)
    if not key:
        side = "text_to_speech" if tts else "speech_to_text"
        raise VoiceKeyMissingError(
            f"{what} needs an OpenAI API key: set voice.{side}.openai.api_key in the config or the "
            "OPENAI_API_KEY environment variable, or choose a free engine "
            "(voice.speech_to_text.provider: vosk | moonshine, voice.text_to_speech.provider: kokoro | piper | espeak).",
            OPENAI_KEY_ENV,
        )
    return key


def _airouter_settings(a: AIRouterSTTConfig | AIRouterTTSConfig, *, what: str, side: str) -> tuple[str, str]:
    """(api_key, model) for AIRouter speech; everything comes from `voice.<side>.airouter` (never hardcoded)."""
    key = a.api_key or os.environ.get(AIROUTER_KEY_ENV)
    if not key:
        raise VoiceKeyMissingError(
            f"{what} needs an AIRouter key: set voice.{side}.airouter.api_key, the AIROUTER_API_KEY environment "
            "variable, or use airouter as the LLM provider (its key is reused).",
            AIROUTER_KEY_ENV,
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


def _moonshine_stt(c: VoiceConfig) -> STTProvider:
    from pai.voice.providers.local_models import ensure_moonshine_model
    from pai.voice.providers.moonshine_stt import MoonshineSTT

    path, arch = ensure_moonshine_model(
        c.local_models.directory, c.speech_to_text.moonshine.model, download=c.local_models.auto_download
    )
    return MoonshineSTT(path, arch)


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


def _kokoro_tts(c: VoiceConfig, client: httpx.AsyncClient | None = None) -> TTSProvider:
    """Self-hosted Kokoro (the pai-whisper speech server). No key needed unless the server demands one."""
    k = c.text_to_speech.kokoro
    return KokoroTTS(
        api_key=k.api_key or NO_API_KEY,
        api_base=k.api_base,
        model=k.model,
        default_voice=k.voice,
        speed=k.speed,
        sample_rate=c.output_sample_rate,
        timeout=k.timeout_seconds,
        client=client,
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
    "moonshine": _moonshine_stt,
    "whisper_server": _whisper_server_stt,
    "fake": lambda c: FakeSTT(),
}.items():
    register_stt(_n, _f)
for _tts_name, _tts_factory in {
    "auto": _auto_tts,
    "openai": _openai_tts,
    "airouter": _airouter_tts,
    "kokoro": _kokoro_tts,
    "piper": _piper_tts,
    "espeak": _espeak_tts,
    "fake": lambda c: FakeTTS(sample_rate=c.output_sample_rate),
}.items():
    register_tts(_tts_name, _tts_factory)


def _build_stt(
    name: str, config: VoiceConfig, client: httpx.AsyncClient | None, cost_tracker: CostTracker | None
) -> STTProvider:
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


def _build_tts(
    name: str, config: VoiceConfig, client: httpx.AsyncClient | None, cost_tracker: CostTracker | None
) -> TTSProvider:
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
    if name == "kokoro":
        return _kokoro_tts(config, client)
    try:
        return _TTS[name](config)
    except KeyError:
        raise VoiceConfigurationError(f"unknown TTS provider {name!r} (known: {sorted(_TTS)})") from None


def _why_not_built(name: str, exc: Exception) -> dict[str, str | None]:
    """The readiness reason of an engine that could not be built (an env var NAME for a missing key, never a value)."""
    logger.warning("voice auto: engine {} cannot be used: {}", name, exc)
    if isinstance(exc, VoiceKeyMissingError):
        return {"build_error": str(exc), "missing_key_env": exc.env_var}
    if isinstance(exc, VoiceConfigurationError):
        return {"build_error": str(exc), "missing_key_env": None}
    return {"build_error": f"not installed on this server ({type(exc).__name__})", "missing_key_env": None}


def _require_one_built(side: str, engines: list[STTEngine] | list[TTSEngine]) -> None:
    if any(e.engine is not None for e in engines):
        return
    reasons = "; ".join(f"{e.name}: {e.unavailable_reason()}" for e in engines)
    raise VoiceConfigurationError(f"no {side} engine in voice auto_order can be used ({reasons})")


def build_stt_chain(
    config: VoiceConfig, *, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> ChainSTT:
    """Build every engine of ``speech_to_text.auto_order`` (only those) and the failover wrapper over them.

    Raises:
        VoiceModelPending: a local engine's model is downloading (voice waits and rebuilds, as in named mode).
        VoiceConfigurationError: no engine of the order could be built.
    """
    order = [_key(p) for p in config.speech_to_text.auto_order or ()]
    engines: list[STTEngine] = []
    for name in order:
        try:
            engines.append(stt_engine(name, _build_stt(name, config, client, cost_tracker)))
        except VoiceModelPending:
            raise
        except _ENGINE_BUILD_ERRORS as exc:
            why = _why_not_built(name, exc)
            engines.append(stt_engine(name, build_error=why["build_error"], missing_key_env=why["missing_key_env"]))
    _require_one_built("speech-to-text", engines)
    chain = ProviderChain(
        STT_FAMILY,
        {e.name: e for e in engines},
        order,
        # each attempt is cut by the wrapper at auto_attempt_timeout_seconds; the chain budget only has to cover them all
        timeout_seconds=config.auto_attempt_timeout_seconds * len(order),
        cooldown_seconds=config.auto_cooldown_seconds,
        error_class=VoiceProviderError,
    )
    return ChainSTT(chain, attempt_timeout_seconds=config.auto_attempt_timeout_seconds)


def build_tts_chain(
    config: VoiceConfig, *, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> ChainTTS:
    """Build every engine of ``text_to_speech.auto_order`` (only those) and the failover wrapper over them.

    Raises:
        VoiceModelPending: a local voice is downloading (voice waits and rebuilds, as in named mode).
        VoiceConfigurationError: no engine of the order could be built.
    """
    order = [_key(p) for p in config.text_to_speech.auto_order or ()]
    engines: list[TTSEngine] = []
    for name in order:
        try:
            engines.append(tts_engine(name, _build_tts(name, config, client, cost_tracker)))
        except VoiceModelPending:
            raise
        except _ENGINE_BUILD_ERRORS as exc:
            why = _why_not_built(name, exc)
            engines.append(tts_engine(name, build_error=why["build_error"], missing_key_env=why["missing_key_env"]))
    _require_one_built("text-to-speech", engines)
    chain = ProviderChain(
        TTS_FAMILY,
        {e.name: e for e in engines},
        order,
        # each attempt is cut by the wrapper at auto_attempt_timeout_seconds; the chain budget only has to cover them all
        timeout_seconds=config.auto_attempt_timeout_seconds * len(order),
        cooldown_seconds=config.auto_cooldown_seconds,
        error_class=VoiceProviderError,
    )
    return ChainTTS(
        chain, sample_rate=config.output_sample_rate, attempt_timeout_seconds=config.auto_attempt_timeout_seconds
    )


def create_stt(
    config: VoiceConfig, *, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> STTProvider:
    """The speech-to-text provider the settings choose (with ``auto`` + ``auto_order``: the failover wrapper)."""
    name = _key(config.speech_to_text.provider)
    if name == "auto" and config.speech_to_text.auto_order:
        return build_stt_chain(config, client=client, cost_tracker=cost_tracker)
    return _build_stt(name, config, client, cost_tracker)


def create_tts(
    config: VoiceConfig, *, client: httpx.AsyncClient | None = None, cost_tracker: CostTracker | None = None
) -> TTSProvider:
    """The text-to-speech provider the settings choose (with ``auto`` + ``auto_order``: the failover wrapper)."""
    name = _key(config.text_to_speech.provider)
    if name == "auto" and config.text_to_speech.auto_order:
        return build_tts_chain(config, client=client, cost_tracker=cost_tracker)
    return _build_tts(name, config, client, cost_tracker)

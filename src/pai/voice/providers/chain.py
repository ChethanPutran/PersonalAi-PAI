"""Voice engines as `ServiceProvider`s and the auto-mode failover wrappers (PAI-BIP-010 phase D).

* `VoiceEngine`: one speech-to-text or text-to-speech engine seen as a provider: either BUILT (ready) or the reason it
  could not be built (a missing key names the environment variable, never its value; a missing program or model is
  `unavailable`). Only engines in use are built: building Vosk or Piper can start a model download.
* `ChainSTT` / `ChainTTS`: the `STTProvider` / `TTSProvider` used when a side is ``provider: auto`` with an
  ``auto_order``. They fail over only where it is invisible to the user: an STT stream that cannot OPEN, a TTS segment
  that fails BEFORE its first audio chunk. A failure after that is raised as it is today (half a sentence from one
  voice and the rest from another, or a transcript stitched from two engines, would be worse than an error).

Not here: building the engines (`pai.voice.providers.factory`) and the realtime session (`pai.voice.session`).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Sequence
from enum import StrEnum

import httpx
from loguru import logger

from pai.common.provider import ServiceProvider
from pai.config.models.voice import STT_FAMILY, TTS_FAMILY
from pai.voice.protocols import STTProvider, STTStream, TTSProvider
from pai.voice.providers.errors import VoiceProviderError
from pai_providers import ProviderChain, ProviderFailure, Readiness, ReadinessState


class VoiceOperation(StrEnum):
    """The one operation of each voice side (what readiness and the chain span name)."""

    TRANSCRIBE = "transcribe"
    SYNTHESIZE = "synthesize"


#: engine names that call a paid service with a key
KEYED_ENGINE_PREFIXES = ("openai", "airouter")
#: what closing an engine or its stream may raise (sockets, subprocesses, HTTP clients, provider errors)
_CLOSE_ERRORS = (OSError, RuntimeError, httpx.HTTPError)
STT_KIND = "speech-to-text"
TTS_KIND = "text-to-speech"


class VoiceEngine[E](ServiceProvider):
    """One voice engine of one side: the built engine, or why it could not be built. Never calls the service."""

    def __init__(
        self,
        name: str,
        *,
        family: str,
        kind: str,
        operation: VoiceOperation,
        engine: E | None = None,
        build_error: str | None = None,
        missing_key_env: str | None = None,
    ) -> None:
        self.name = name
        self.family = family
        self.kind = kind
        self.needs_key = name.startswith(KEYED_ENGINE_PREFIXES)
        self.engine = engine
        self.error_class = VoiceProviderError
        self._operation = operation
        self._build_error = build_error
        self._missing_key_env = missing_key_env

    def operations(self) -> frozenset[str]:
        return frozenset({self._operation.value})

    def unavailable_reason(self) -> str | None:
        if self.engine is not None:
            return None
        return self._build_error or "could not be built"

    def readiness(self, operation: str | None = None) -> Readiness:
        """Ready when built; a missing key names its environment variable; any other build failure is unavailable."""
        ops = sorted(self.operations())
        if self.engine is None and self._missing_key_env:
            return Readiness(
                provider=self.name,
                family=self.family,
                state=ReadinessState.MISSING_KEY,
                needs_key=self.needs_key,
                env_var=self._missing_key_env,
                operations=ops,
                detail=f"no API key: set {self._missing_key_env}",
            )
        missing = self.unavailable_reason()
        if missing:
            state, detail = ReadinessState.UNAVAILABLE, missing
        elif operation is not None and operation not in self.operations():
            state, detail = ReadinessState.UNSUPPORTED, f"cannot do '{operation}'"
        else:
            state, detail = ReadinessState.READY, "API key set" if self.needs_key else "ready"
        return Readiness(
            provider=self.name,
            family=self.family,
            state=state,
            needs_key=self.needs_key,
            operations=ops,
            detail=detail,
        )


STTEngine = VoiceEngine[STTProvider]
TTSEngine = VoiceEngine[TTSProvider]


def stt_engine(
    name: str,
    engine: STTProvider | None = None,
    *,
    build_error: str | None = None,
    missing_key_env: str | None = None,
) -> STTEngine:
    """A speech-to-text engine: built, or why it could not be built."""
    return VoiceEngine(
        name,
        family=STT_FAMILY,
        kind=STT_KIND,
        operation=VoiceOperation.TRANSCRIBE,
        engine=engine,
        build_error=build_error,
        missing_key_env=missing_key_env,
    )


def tts_engine(
    name: str,
    engine: TTSProvider | None = None,
    *,
    build_error: str | None = None,
    missing_key_env: str | None = None,
) -> TTSEngine:
    """A text-to-speech engine: built, or why it could not be built."""
    return VoiceEngine(
        name,
        family=TTS_FAMILY,
        kind=TTS_KIND,
        operation=VoiceOperation.SYNTHESIZE,
        engine=engine,
        build_error=build_error,
        missing_key_env=missing_key_env,
    )


def _built[E](engines: Sequence[VoiceEngine[E]]) -> list[E]:
    return [e.engine for e in engines if e.engine is not None]


async def _close_quietly(gen: AsyncIterator[bytes]) -> None:
    """Close a provider's audio generator (that closes its HTTP stream or stops its worker)."""
    aclose = getattr(gen, "aclose", None)
    if aclose is None:
        return
    try:
        await aclose()
    except _CLOSE_ERRORS as exc:  # closing after a failure: the failure itself is what gets reported
        logger.debug("voice: closing an engine's audio stream failed: {}", type(exc).__name__)


async def _close_engines(engines: Sequence[STTProvider | TTSProvider]) -> None:
    """Close every built engine; one failing to close must not keep the others open."""
    for engine in engines:
        try:
            await engine.aclose()
        except _CLOSE_ERRORS as exc:  # shutdown: logged, the others still close
            logger.warning("voice: closing engine {} failed: {}", engine.name, type(exc).__name__)


async def _attempt[T](engine: STTEngine | TTSEngine, timeout_seconds: float, step: Awaitable[T]) -> T:
    """One engine's attempt, cut at ``timeout_seconds``: a slow engine is a TIMEOUT failure (the next one is tried and
    its circuit counts it), instead of eating the whole chain budget while the user waits in silence."""
    try:
        return await asyncio.wait_for(step, timeout=timeout_seconds)
    except TimeoutError:
        raise VoiceProviderError(
            f"The '{engine.name}' {engine.kind} engine took longer than {timeout_seconds:g} s.",
            failure=ProviderFailure.TIMEOUT,
        ) from None


class ChainSTT:
    """Speech-to-text over ``auto_order``: each utterance opens its stream on the first engine that can open one."""

    name = "auto"

    def __init__(self, chain: ProviderChain[STTEngine], *, attempt_timeout_seconds: float) -> None:
        self.chain = chain
        self.attempt_timeout_seconds = attempt_timeout_seconds
        built = _built([chain.providers[n] for n in chain.order])
        # Live captions are promised to the client only when every engine that may answer gives them.
        self.supports_partials = bool(built) and all(p.supports_partials for p in built)

    async def open(self, *, sample_rate: int, language: str | None) -> STTStream:
        """The first engine whose stream opens; a failure after it opened is that engine's (no failover).

        Raises:
            VoiceProviderError: no engine could open a stream (lists what was tried), or an engine's own non-failover
                error.
        """

        async def start(engine: STTEngine) -> STTStream:
            assert engine.engine is not None  # the chain only calls READY (built) engines
            return await _attempt(
                engine,
                self.attempt_timeout_seconds,
                engine.engine.open(sample_rate=sample_rate, language=language),
            )

        res = await self.chain.run(VoiceOperation.TRANSCRIBE.value, start)
        if res.tried:
            logger.info("voice stt: {} answered after {}", res.provider, [a.provider for a in res.tried])
        return res.value

    async def aclose(self) -> None:
        built = _built(list(self.chain.providers.values()))
        await _close_engines(built)


class ChainTTS:
    """Text-to-speech over ``auto_order``: each segment is spoken by the first engine that produces its first chunk."""

    name = "auto"

    def __init__(self, chain: ProviderChain[TTSEngine], *, sample_rate: int, attempt_timeout_seconds: float) -> None:
        self.chain = chain
        self.attempt_timeout_seconds = attempt_timeout_seconds
        self.sample_rate = sample_rate  # every engine is built with voice.output_sample_rate

    async def synthesize(
        self, text: str, *, voice: str | None = None, language: str | None = None
    ) -> AsyncGenerator[bytes, None]:
        """Yield the segment's PCM from one engine. Failover happens only before the first chunk.

        ``voice`` goes to the FIRST engine of the order only: voice names are engine-specific, so a fallback speaks
        with its own default voice rather than failing on (or misreading) another engine's voice name.
        """
        first_choice = self.chain.order[0] if self.chain.order else None

        async def start(engine: TTSEngine) -> tuple[AsyncIterator[bytes], bytes | None]:
            assert engine.engine is not None  # the chain only calls READY (built) engines
            gen = engine.engine.synthesize(
                text, voice=voice if engine.name == first_choice else None, language=language
            ).__aiter__()
            try:
                first = await _attempt(engine, self.attempt_timeout_seconds, anext(gen))
            except StopAsyncIteration:
                return gen, None
            except BaseException:  # a failure, a timeout or barge-in: never leave the engine's stream open
                await _close_quietly(gen)
                raise
            return gen, first

        res = await self.chain.run(VoiceOperation.SYNTHESIZE.value, start)
        gen, first = res.value
        try:
            if first is None:
                return
            yield first
            async for chunk in gen:
                yield chunk
        finally:
            await _close_quietly(gen)

    async def aclose(self) -> None:
        built = _built(list(self.chain.providers.values()))
        await _close_engines(built)


__all__ = [
    "ChainSTT",
    "ChainTTS",
    "STTEngine",
    "TTSEngine",
    "VoiceEngine",
    "VoiceOperation",
    "stt_engine",
    "tts_engine",
]

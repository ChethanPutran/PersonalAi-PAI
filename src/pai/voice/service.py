"""Process-wide voice facilities: providers, per-user session limits, availability."""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any

from loguru import logger

from pai.common.provider import ProviderFamilyView, ProviderHealth, ProviderMode, Readiness
from pai.config.models.voice import STT_FAMILY, TTS_FAMILY, VoiceConfig
from pai.voice.models import Capabilities, Limits, SessionReady
from pai.voice.protocols import STTProvider, TTSProvider
from pai.voice.providers.chain import ChainSTT, ChainTTS, stt_engine, tts_engine
from pai.voice.providers.errors import VoiceModelPending
from pai.voice.session import TurnRunner, VoiceSession

if TYPE_CHECKING:
    from pai.llm.cost import CostTracker


_closing: set[asyncio.Future[None]] = set()  # strong references so a pending close is not garbage collected


def _close_later(provider: STTProvider | TTSProvider) -> None:
    task = asyncio.ensure_future(provider.aclose())
    _closing.add(task)
    task.add_done_callback(_closing.discard)


class VoiceUnavailable(RuntimeError):
    """Voice is disabled or its providers could not be built (no API key...)."""


class VoiceService:
    def __init__(
        self,
        config: VoiceConfig,
        *,
        stt: STTProvider | None,
        tts: TTSProvider | None,
        runner: TurnRunner | None,
        unavailable_reason: str = "",
    ) -> None:
        self.config, self.stt, self.tts, self.runner = config, stt, tts, runner
        self._reason = unavailable_reason
        self._active: Counter[str] = Counter()
        self._sessions: set[VoiceSession] = set()  # live VoiceSession objects (closed on shutdown)
        self._base_runner = runner  # kept so a settings reload can rebuild the providers

    @classmethod
    def build(
        cls,
        config: VoiceConfig,
        runner: TurnRunner | None,
        cost_tracker: CostTracker | None = None,
        _owner: VoiceService | None = None,
    ) -> VoiceService:
        """Never raises: a deployment without voice keys must still start the server."""
        if not config.enabled:
            svc = cls(config, stt=None, tts=None, runner=None, unavailable_reason="voice is disabled")
        else:
            try:
                from pai.voice.providers.factory import create_stt, create_tts

                svc = cls(
                    config,
                    stt=create_stt(config, cost_tracker=cost_tracker),
                    tts=create_tts(config, cost_tracker=cost_tracker),
                    runner=runner,
                )
            except VoiceModelPending as exc:
                logger.info("Voice waiting for a model download: {}", exc)
                svc = cls(config, stt=None, tts=None, runner=None, unavailable_reason=str(exc))
                owner = _owner or svc
                exc.future.add_done_callback(lambda fut: owner._model_download_done(fut, config, cost_tracker))
            except Exception as exc:  # noqa: BLE001 - build never raises; a missing key must not stop the server
                logger.warning("Voice unavailable: {}", exc)
                svc = cls(config, stt=None, tts=None, runner=None, unavailable_reason=str(exc))
        svc._base_runner = runner
        return svc

    def _model_download_done(self, fut: Future[Any], config: VoiceConfig, cost_tracker: CostTracker | None) -> None:
        """Runs on the download thread. Success: rebuild the providers (the next missing model, if any, starts its own
        download and comes back here). Failure: say why voice stays off. Skipped if settings changed meanwhile."""
        if self.config is not config:
            return
        if fut.exception() is not None:
            self._reason = f"model download failed: {fut.exception()}"
            return
        self.reload(config, cost_tracker)

    def reload(
        self, config: VoiceConfig, cost_tracker: CostTracker | None = None, *, close_after_seconds: float = 120.0
    ) -> None:
        """Apply new voice settings to the RUNNING service (settings reload). Sessions already open keep the providers
        they started with (closed after a grace period); new sessions use the new ones."""
        import asyncio

        fresh = type(self).build(config, self._base_runner, cost_tracker, _owner=self)
        old = [p for p in (self.stt, self.tts) if p is not None]
        self.config, self.stt, self.tts, self.runner, self._reason = (
            fresh.config,
            fresh.stt,
            fresh.tts,
            fresh.runner,
            fresh._reason,
        )
        try:
            loop = asyncio.get_running_loop()
            for p in old:
                loop.call_later(close_after_seconds, _close_later, p)
        except RuntimeError:
            pass

    _KEYED = ("openai", "airouter")  # provider names that call a paid service with a key

    def health(self) -> list[ProviderHealth]:
        """Speech-to-text and text-to-speech rows for the admin providers list. Never calls a service. A provider that
        exists was built, so its key (if it needs one) is present; otherwise both rows say why voice is unavailable."""
        rows = []
        for kind, p, cfg_name in (
            ("speech-to-text", self.stt, self.config.speech_to_text.provider),
            ("text-to-speech", self.tts, self.config.text_to_speech.provider),
        ):
            if p is None:
                name = str(getattr(cfg_name, "value", cfg_name))
                rows.append(
                    ProviderHealth(name, kind, False, name.startswith(self._KEYED), self._reason or "unavailable")
                )
            else:
                keyed = p.name.startswith(self._KEYED)
                rows.append(ProviderHealth(p.name, kind, True, keyed, "API key set" if keyed else "ready"))
        return rows

    def family_views(self) -> list[ProviderFamilyView]:
        """Speech-to-text and text-to-speech for the admin providers view (PAI-BIP-010). Never calls a service.

        Auto with an order: every engine of the order with its readiness and circuit. Otherwise the one engine in use
        (``auto`` without an order shows the engine it picked). Engines that are not in use are not listed: building
        one to read its readiness could start a model download.
        """
        views = []
        sides: tuple[tuple[str, STTProvider | TTSProvider | None, object], ...] = (
            (STT_FAMILY, self.stt, self.config.speech_to_text.provider),
            (TTS_FAMILY, self.tts, self.config.text_to_speech.provider),
        )
        for family, provider, configured in sides:
            if isinstance(provider, (ChainSTT, ChainTTS)):
                chain = provider.chain
                views.append(
                    ProviderFamilyView(
                        family=family, mode=ProviderMode.AUTO, order=list(chain.order), providers=chain.readiness()
                    )
                )
                continue
            name = provider.name if provider is not None else str(getattr(configured, "value", configured))
            views.append(
                ProviderFamilyView(
                    family=family,
                    mode=ProviderMode.NAMED,
                    active=name,
                    order=[name],
                    providers=[self._engine_readiness(family, name, provider)],
                )
            )
        return views

    def _engine_readiness(self, family: str, name: str, provider: STTProvider | TTSProvider | None) -> Readiness:
        reason = None if provider is not None else (self._reason or "unavailable")
        if family == STT_FAMILY:
            stt = provider if isinstance(provider, STTProvider) else None
            return stt_engine(name, stt, build_error=reason).readiness()
        tts = provider if isinstance(provider, TTSProvider) else None
        return tts_engine(name, tts, build_error=reason).readiness()

    @property
    def available(self) -> bool:
        return self.stt is not None and self.tts is not None and self.runner is not None

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    def try_acquire(self, user_id: str) -> bool:
        if self._active[user_id] >= self.config.limits.max_sessions_per_user:
            return False
        self._active[user_id] += 1
        return True

    def register(self, session: VoiceSession) -> None:
        self._sessions.add(session)

    def unregister(self, session: VoiceSession) -> None:
        self._sessions.discard(session)

    @property
    def active_sessions(self) -> int:
        return len(self._sessions)

    def release(self, user_id: str) -> None:
        self._active[user_id] -= 1
        if self._active[user_id] <= 0:
            del self._active[user_id]

    def ready_event(self, *, voice_session_id: str, chat_session_id: str, input_rate: int) -> SessionReady:
        assert self.stt is not None and self.tts is not None
        lim = self.config.limits
        return SessionReady(
            voice_session_id=voice_session_id,
            chat_session_id=chat_session_id,
            input_sample_rate=input_rate,
            output_sample_rate=self.tts.sample_rate,
            limits=Limits(
                max_utterance_seconds=lim.max_utterance_seconds,
                idle_timeout_seconds=lim.idle_timeout_seconds,
                max_session_seconds=lim.max_session_seconds,
            ),
            capabilities=Capabilities(
                stt=self.stt.name,
                tts=self.tts.name,
                partial_transcripts=self.stt.supports_partials,
                barge_in=self.config.barge_in,
            ),
        )

    async def aclose(self) -> None:
        # End every live conversation first (each client gets `session.ended`), then the engines.
        sessions = list(self._sessions)
        if sessions:
            await asyncio.gather(*(s.close("server_shutdown") for s in sessions), return_exceptions=True)
        self._sessions.clear()
        for p in (self.stt, self.tts):
            if p is not None:
                with contextlib.suppress(Exception):
                    await p.aclose()

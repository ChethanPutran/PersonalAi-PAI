"""Free, offline, STREAMING speech-to-text with Moonshine (CPU), with captions while the user talks.

Recognition runs in worker threads and never blocks the event loop. A model knows one language: ``language`` is accepted
for interface compatibility but the model decides. The phone and desktop app run the same models on the device.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any  # moonshine_voice is optional and has no type stubs

import numpy as np
from loguru import logger

from pai.voice.protocols import TranscriptEvent
from pai.voice.providers.errors import VoiceConfigurationError, VoiceProviderError
from pai_providers import ProviderFailure

#: audio between two caption updates; the library waits longer by itself when the machine cannot keep up
CAPTION_INTERVAL_SECONDS = 0.3
_PCM16_SCALE = 32768.0


class MoonshineSTTStream:
    """One utterance. The library's calls run on worker threads, one at a time (``_lock``)."""

    def __init__(self, stream: Any, sample_rate: int, pool: ThreadPoolExecutor) -> None:
        self._stream, self._rate, self._pool = stream, sample_rate, pool
        self._lock = threading.Lock()
        self._lines: dict[int, str] = {}  # line id -> its words so far, in the order the lines began
        self._error: Exception | None = None
        self._last_caption = ""
        self._events: asyncio.Queue[TranscriptEvent | None] = asyncio.Queue()
        self._closed = False
        self._finished = False
        stream.add_listener(self._on_event)

    def _on_event(self, event: Any) -> None:
        error = getattr(event, "error", None)
        if error is not None:
            self._error = error
            return
        self._lines[event.line.line_id] = (event.line.text or "").strip()

    def _text(self) -> str:
        return " ".join(text for text in self._lines.values() if text)

    def _add(self, pcm: bytes) -> str:
        samples = np.frombuffer(pcm[: len(pcm) & ~1], dtype="<i2").astype(np.float32) / _PCM16_SCALE
        with self._lock:
            if not self._closed:
                self._stream.add_audio(samples.tolist(), self._rate)
            return self._text()

    def _stop(self) -> str:
        with self._lock:
            if self._closed:
                return ""
            self._stream.stop()  # decodes what is left; it reports a failure as an event instead of raising
            if self._error is not None:
                raise VoiceProviderError("Moonshine could not finish the transcript", failure=ProviderFailure.BAD_REPLY)
            return self._text()

    def _close(self) -> None:
        with self._lock:
            self._stream.close()

    async def push(self, pcm: bytes) -> None:
        """Feed audio; a caption follows when the words changed."""
        if self._closed or self._finished or not pcm:
            return
        text = await asyncio.get_running_loop().run_in_executor(self._pool, self._add, pcm)
        if text and text != self._last_caption:
            self._last_caption = text
            self._events.put_nowait(TranscriptEvent(text=text))

    async def partials(self) -> AsyncIterator[TranscriptEvent]:
        """The words so far, until the stream is finished or closed."""
        while (event := await self._events.get()) is not None:
            yield event
        self._events.put_nowait(None)  # a second reader ends too

    async def finish(self) -> str:
        """The final transcript.

        Raises:
            VoiceProviderError: the library failed on the last of the audio.
        """
        if self._closed:
            return ""
        self._finished = True
        try:
            return await asyncio.get_running_loop().run_in_executor(self._pool, self._stop)
        finally:
            self._events.put_nowait(None)

    async def aclose(self) -> None:
        """Release the library's stream (waits for a running recognition step on a worker, not here)."""
        if self._closed:
            return
        self._closed = True
        self._events.put_nowait(None)
        try:
            self._pool.submit(self._close)
        except RuntimeError:  # the engine was closed first, which released its streams
            logger.debug("moonshine: stream closed after its engine")


class MoonshineSTT:
    """The Moonshine engine: one loaded model, one library stream per utterance."""

    name = "moonshine"
    supports_partials = True

    def __init__(self, model_path: Path, arch: int, *, workers: int = 2) -> None:
        try:
            from moonshine_voice.moonshine_api import ModelArch
            from moonshine_voice.transcriber import Transcriber
        except ImportError as exc:
            raise VoiceConfigurationError(
                "Moonshine is not installed. Install the free local voice extras: "
                "pip install 'ai-personal-agent[voice-local]' (or: pip install moonshine-voice)"
            ) from exc
        logger.info("Loading Moonshine model from {}", model_path)
        self._transcriber = Transcriber(model_path, ModelArch(arch), update_interval=CAPTION_INTERVAL_SECONDS)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="moonshine")

    async def open(self, *, sample_rate: int, language: str | None) -> MoonshineSTTStream:
        """Start one utterance; the library resamples from the client's rate."""

        def start() -> Any:  # the library's Stream
            stream = self._transcriber.create_stream()
            stream.start()
            return stream

        stream = await asyncio.get_running_loop().run_in_executor(self._pool, start)
        return MoonshineSTTStream(stream, sample_rate, self._pool)

    async def aclose(self) -> None:
        """Unload the model once the steps already queued are done."""
        self._pool.submit(self._transcriber.close)
        self._pool.shutdown(wait=False)

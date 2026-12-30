"""Free, offline neural text-to-speech with Piper. CPU only, natural-sounding voices.

Piper synthesizes sentence by sentence; each sentence is handed to the event loop as soon as
it exists, so the first audio arrives long before the whole text is done. Synthesis runs in
a worker thread; cancelling the consumer stops it at the next sentence boundary.

Several voices: the configured voice is loaded at start (and always stays loaded); any other voice from ``allowed_voices`` (the
catalog a user may pick from) is downloaded if needed and loaded in the background the first time somebody asks for it, up to
``max_loaded`` of them at once (the least recently used is dropped). A voice whose files are here is waited for (a second or two), so a
reply never begins in another voice; only while it is still being downloaded does the default voice speak. A name outside ``allowed_voices`` is ignored (it can never trigger a download).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Collection
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from loguru import logger

from pai.voice.audio import iter_chunks, resample
from pai.voice.providers.errors import VoiceConfigurationError, VoiceProviderError
from pai_providers import ProviderFailure

_CHUNK_MS = 60
_LOAD_WAIT_SECONDS = 15.0  # longest wait for a chosen voice that is on disk; then the default speaks


class PiperTTS:
    name = "piper"
    supports_voice_choice = True

    def __init__(
        self,
        voice_path: Path,
        *,
        sample_rate: int = 24000,
        workers: int = 2,
        voices_dir: Path | None = None,
        allowed_voices: Collection[str] = (),
        auto_download: bool = False,
        max_loaded: int = 3,
    ) -> None:
        try:
            from piper import PiperVoice
        except ImportError as exc:
            raise VoiceConfigurationError(
                "Piper is not installed. Install the free local voice extras: "
                "pip install 'ai-personal-agent[voice-local]' (or: pip install piper-tts)"
            ) from exc
        self._piper_voice_cls = PiperVoice
        self.sample_rate = sample_rate
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="piper")
        self.default_voice = Path(voice_path).stem
        self._dir = Path(voices_dir) if voices_dir is not None else Path(voice_path).parent
        self._allowed = {*allowed_voices, self.default_voice}
        self._auto_download = auto_download
        self._max_extra = max(0, max_loaded)
        self._extra: OrderedDict[str, object] = OrderedDict()  # other loaded voices, least recently used first
        self._extra_lock = threading.Lock()
        self._jobs: dict[str, threading.Thread] = {}  # voices being downloaded / loaded right now
        self._job_errors: dict[str, str] = {}
        # Loading the model takes seconds (20 s on a busy machine) and the first synthesis is cold (~3 s,
        # then ~0.4 s): do both in the background so the server starts at once and the first spoken reply
        # is already warm. synthesize() waits for it if a request arrives earlier.
        self._voice: Any = None
        self._load_error: BaseException | None = None
        self._ready = threading.Event()
        threading.Thread(
            target=self._load_and_warm, args=(PiperVoice, voice_path), daemon=True, name="piper-load"
        ).start()

    def _load_and_warm(self, piper_voice_cls: Any, voice_path: Path) -> None:
        try:
            logger.info("Loading Piper voice from {}", voice_path)
            self._voice = piper_voice_cls.load(str(voice_path))
            for _ in self._voice.synthesize("Hello."):  # warm the runtime
                pass
            logger.info("Piper voice ready")
        except BaseException as exc:  # noqa: BLE001 - reported on first use
            self._load_error = exc
            logger.warning("Piper voice failed to load: {}", exc)
        finally:
            self._ready.set()

    # ------------------------------------------------------------- other voices (per user choice)

    def is_allowed(self, name: str) -> bool:
        return name in self._allowed

    def permit(self, name: str) -> None:
        """Let ``name`` be prepared and spoken (the admin sample route checks it against the catalog first)."""
        self._allowed.add(name)

    def is_installed(self, name: str) -> bool:
        onnx = self._dir / f"{name}.onnx"
        return onnx.exists() and Path(f"{onnx}.json").exists()

    def is_loaded(self, name: str) -> bool:
        if name == self.default_voice:
            return self._voice is not None
        with self._extra_lock:
            return name in self._extra

    def status(self, name: str) -> str:
        """ready | preparing (downloading or loading) | missing (not downloaded, nobody asked yet) | failed | unavailable"""
        if not self.is_allowed(name):
            return "unavailable"
        if self.is_loaded(name):
            return "ready"
        job = self._jobs.get(name)
        if job is not None and job.is_alive():
            return "preparing"
        if name in self._job_errors:
            return "failed"
        return "preparing" if self.is_installed(name) else "missing"

    def prepare(self, name: str) -> bool:
        """Start whatever is needed so ``name`` can be spoken (download, load); never blocks. True = usable right now."""
        if not self.is_allowed(name):
            return False
        if self.is_loaded(name):
            return True
        with self._extra_lock:
            job = self._jobs.get(name)
            if job is not None and job.is_alive():
                return False
            if not self.is_installed(name) and not self._auto_download:
                self._job_errors[name] = "not downloaded and downloads are off (voice.local_models.auto_download)"
                return False
            self._job_errors.pop(name, None)
            thread = self._jobs[name] = threading.Thread(
                target=self._prepare_job, args=(name,), daemon=True, name=f"piper-{name}"
            )
        thread.start()
        return False

    def _prepare_job(self, name: str) -> None:
        from pai.voice.providers.errors import VoiceModelPending
        from pai.voice.providers.local_models import ensure_piper_voice

        try:
            for _ in range(2):  # first call starts the download, the second finds the files
                try:
                    path = ensure_piper_voice(str(self._dir), name, download=self._auto_download)
                    break
                except VoiceModelPending as pending:
                    pending.future.result()  # raises the download's error, if any
            else:
                raise VoiceProviderError("the voice did not finish downloading", failure=ProviderFailure.NOT_CONFIGURED)
            logger.info("Loading extra Piper voice {}", name)
            voice = self._piper_voice_cls.load(str(path))
            for _ in voice.synthesize("Hello."):
                pass
            with self._extra_lock:
                self._extra[name] = voice
                while len(self._extra) > self._max_extra:
                    dropped, _old = self._extra.popitem(last=False)
                    logger.info("Piper voice {} unloaded (more than {} extra voices loaded)", dropped, self._max_extra)
            logger.info("Extra Piper voice {} ready", name)
        except BaseException as exc:  # noqa: BLE001 - kept for status(), never raised here
            self._job_errors[name] = str(exc)[:200]
            logger.warning("Piper voice {} could not be prepared: {}", name, exc)

    async def ready(self, name: str, timeout: float = 30.0) -> bool:
        """Wait (up to ``timeout`` seconds) until ``name`` is usable; starts its download/load first."""
        if self.prepare(name):
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            if self.is_loaded(name):
                return True
            if self.status(name) in ("failed", "unavailable"):
                return False
        return False

    def _voice_for(self, name: str | None) -> Any:
        """The loaded voice to speak with: the requested one, or the default while that one is not usable."""
        if not name or name == self.default_voice or not self.is_allowed(name):
            return self._voice
        with self._extra_lock:
            voice = self._extra.get(name)
            if voice is not None:
                self._extra.move_to_end(name)
                return voice
        self.prepare(name)
        return self._voice

    async def synthesize(
        self,
        text: str,
        *,
        voice: str | None = None,
        language: str | None = None,
    ) -> AsyncIterator[bytes]:
        text = text.strip()
        if not text:
            return
        loop = asyncio.get_running_loop()
        if not self._ready.is_set():
            await asyncio.to_thread(self._ready.wait)
        if self._voice is None:
            raise VoiceProviderError(
                f"Piper voice is not available: {self._load_error}", failure=ProviderFailure.NOT_CONFIGURED
            )
        if voice and self.status(voice) == "preparing" and self.is_installed(voice):
            await self.ready(voice, timeout=_LOAD_WAIT_SECONDS)
        speaker = self._voice_for(voice)
        queue: asyncio.Queue[object] = asyncio.Queue(maxsize=8)  # backpressure on the worker
        stop = threading.Event()
        END = object()

        def work() -> None:
            try:
                for chunk in speaker.synthesize(text):
                    if stop.is_set():
                        return
                    pcm = resample(chunk.audio_int16_bytes, chunk.sample_rate, self.sample_rate)
                    fut = asyncio.run_coroutine_threadsafe(queue.put(pcm), loop)
                    while not stop.is_set():
                        try:
                            fut.result(timeout=0.2)
                            break
                        except TimeoutError:
                            continue
            except Exception as exc:  # noqa: BLE001 - reported to the consumer
                asyncio.run_coroutine_threadsafe(queue.put(exc), loop)
            finally:
                if not stop.is_set():
                    asyncio.run_coroutine_threadsafe(queue.put(END), loop)

        job = loop.run_in_executor(self._pool, work)
        step = self.sample_rate * _CHUNK_MS // 1000 * 2
        try:
            while True:
                item = await queue.get()
                if item is END:
                    return
                if isinstance(item, Exception):
                    raise VoiceProviderError(
                        f"Piper synthesis failed: {item}", failure=ProviderFailure.BAD_REPLY
                    ) from item
                for piece in iter_chunks(item, step):  # type: ignore[arg-type]
                    yield piece
        finally:
            stop.set()  # consumer left: stop the worker
            job.cancel()

    async def aclose(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

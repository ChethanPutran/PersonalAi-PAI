"""Kokoro text-to-speech: a free, natural neural voice from a self-hosted, OpenAI-compatible speech server.

The server is the same `pai-whisper` (Speaches) service that does Whisper speech-to-text; Kokoro-FastAPI speaks the same
API. Not here: installing the model on the server (`pai.voice.whisper_install`).
"""

from __future__ import annotations

import httpx

from pai.voice.providers.openai_tts import OpenAITTS
from pai_providers import ProviderFailure, classify_status

#: the placeholder key sent to a server that was started without one
NO_API_KEY = "none"


class KokoroTTS(OpenAITTS):
    """The OpenAI speech API pointed at a self-hosted Kokoro server (24 kHz PCM, no cost)."""

    name = "kokoro"
    label = "Kokoro TTS"

    def _failure_of(self, status_code: int) -> ProviderFailure:
        # 404 = the model is not installed on the server: a setup problem, so auto mode may use the next engine.
        if status_code == httpx.codes.NOT_FOUND:
            return ProviderFailure.NOT_CONFIGURED
        return classify_status(status_code)

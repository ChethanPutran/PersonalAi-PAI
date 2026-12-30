"""Make sure the Whisper and Kokoro models chosen in the settings are installed on the self-hosted speech server
(`pai-whisper`, Speaches).

Speaches never downloads a model on a transcription or speech request (404 "not installed locally"); it must be installed once with
`POST /v1/models/{id}`. The settings reload calls `schedule_whisper_install` and `schedule_kokoro_install` when voice settings change, so picking a new model
in the admin panel installs it in the background. The only outbound calls are to the servers the admin configured
(`voice.speech_to_text.whisper.api_base`, `voice.text_to_speech.kokoro.api_base`). Never raises: a failure is logged and the next reload retries.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

import httpx
from loguru import logger

from pai.config.models.voice import TTSProviderName, VoiceConfig

_HTTP_OK = 200
_INSTALL_TIMEOUT = 1800.0  # a large model is several GB
_in_flight: dict[str, asyncio.Task[Any]] = {}
_tasks: set[asyncio.Task[Any]] = set()


def _headers(api_key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key and api_key != "none" else {}


async def ensure_whisper_model(
    api_base: str, model: str, api_key: str | None = None, client: httpx.AsyncClient | None = None
) -> str:
    """Return "present", "installed" or "failed: <reason>"."""
    base = api_base.rstrip("/")
    own = client is None
    client = client or httpx.AsyncClient()
    headers = _headers(api_key)
    try:
        r = await client.get(f"{base}/models", headers=headers, timeout=15)
        if r.status_code == _HTTP_OK:
            ids = {m.get("id") for m in (r.json().get("data") or []) if isinstance(m, dict)}
            if model in ids:
                return "present"
        logger.info("speech server: installing model {} on {}", model, base)
        r = await client.post(f"{base}/models/{quote(model, safe='/')}", headers=headers, timeout=_INSTALL_TIMEOUT)
        if r.status_code in (200, 201):
            return "installed"
        return f"failed: HTTP {r.status_code} {r.text[:200]}"
    except (httpx.HTTPError, ValueError) as exc:
        return f"failed: {type(exc).__name__}: {exc}"[:300]
    finally:
        if own:
            await client.aclose()


def _schedule_install(label: str, api_base: str, model: str, api_key: str | None) -> str:
    """Check/install ``model`` on the speech server in the background. Returns a short note."""
    key = f"{api_base}|{model}"
    if key in _in_flight:
        return f"{label} model {model} is already being checked"

    async def run() -> None:
        try:
            result = await ensure_whisper_model(api_base, model, api_key)
            (logger.info if not result.startswith("failed") else logger.warning)(
                "{} model {}: {}", label, model, result
            )
        finally:
            _in_flight.pop(key, None)

    task = asyncio.get_running_loop().create_task(run())
    _in_flight[key] = task
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return f"checking/installing {label} model {model} in the background"


def schedule_whisper_install(voice_config: Any) -> str:
    """Start the install in the background when the Whisper server is the chosen engine. Returns a short note."""
    stt = voice_config.speech_to_text
    if str(getattr(stt.provider, "value", stt.provider)) != "whisper_server":
        return ""
    return _schedule_install("whisper", stt.whisper.api_base, stt.whisper.model, stt.whisper.api_key)


def schedule_kokoro_install(voice_config: VoiceConfig) -> str:
    """The same for Kokoro, when it is the chosen voice or one of the engines of the auto order."""
    tts = voice_config.text_to_speech
    in_auto_order = tts.provider is TTSProviderName.AUTO and TTSProviderName.KOKORO in (tts.auto_order or ())
    if tts.provider is not TTSProviderName.KOKORO and not in_auto_order:
        return ""
    return _schedule_install("kokoro", tts.kokoro.api_base, tts.kokoro.model, tts.kokoro.api_key)

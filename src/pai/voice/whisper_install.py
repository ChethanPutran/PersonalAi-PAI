"""Make sure the model chosen in the settings is installed on the self-hosted Whisper server (`pai-whisper`, Speaches).

Speaches never downloads a model on a transcription request (404 "not installed locally"); it must be installed once with
`POST /v1/models/{id}`. The settings reload calls `schedule_whisper_install` when voice settings change, so picking a new model
in the admin panel installs it in the background. The only outbound calls are to the Whisper server the admin configured
(`voice.speech_to_text.whisper.api_base`). Never raises: a failure is logged and the next reload retries.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional, Set
from urllib.parse import quote

import httpx
from loguru import logger

_INSTALL_TIMEOUT = 1800.0          # a large model is several GB
_in_flight: Dict[str, "asyncio.Task[Any]"] = {}
_tasks: Set["asyncio.Task[Any]"] = set()


def _headers(api_key: Optional[str]) -> Dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key and api_key != "none" else {}


async def ensure_whisper_model(api_base: str, model: str, api_key: Optional[str] = None,
                               client: Optional[httpx.AsyncClient] = None) -> str:
    """Return "present", "installed" or "failed: <reason>"."""
    base = api_base.rstrip("/")
    own = client is None
    client = client or httpx.AsyncClient()
    headers = _headers(api_key)
    try:
        r = await client.get(f"{base}/models", headers=headers, timeout=15)
        if r.status_code == 200:
            ids = {m.get("id") for m in (r.json().get("data") or []) if isinstance(m, dict)}
            if model in ids:
                return "present"
        logger.info("whisper: installing model {} on {}", model, base)
        r = await client.post(f"{base}/models/{quote(model, safe='/')}", headers=headers, timeout=_INSTALL_TIMEOUT)
        if r.status_code in (200, 201):
            return "installed"
        return f"failed: HTTP {r.status_code} {r.text[:200]}"
    except (httpx.HTTPError, ValueError) as exc:
        return f"failed: {type(exc).__name__}: {exc}"[:300]
    finally:
        if own:
            await client.aclose()


def schedule_whisper_install(voice_config: Any) -> str:
    """Start the install in the background when the Whisper server is the chosen engine. Returns a short note."""
    stt = voice_config.speech_to_text
    if str(getattr(stt.provider, "value", stt.provider)) != "whisper_server":
        return ""
    w = stt.whisper
    key = f"{w.api_base}|{w.model}"
    if key in _in_flight:
        return f"whisper model {w.model} is already being checked"

    async def run() -> None:
        try:
            result = await ensure_whisper_model(w.api_base, w.model, w.api_key)
            (logger.info if not result.startswith("failed") else logger.warning)("whisper model {}: {}", w.model, result)
        finally:
            _in_flight.pop(key, None)

    task = asyncio.get_running_loop().create_task(run())
    _in_flight[key] = task
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return f"checking/installing whisper model {w.model} in the background"

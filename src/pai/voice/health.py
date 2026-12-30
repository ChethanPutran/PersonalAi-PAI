"""Voice health for the admin Resources page: which engines are chosen, whether they can work, how loaded voice is.

Read-only. The only outbound calls are one short GET to the `/health` of each self-hosted speech server in use (the URL the
admin configured): Whisper when `voice.speech_to_text.provider` is `whisper_server`, Kokoro when
`voice.text_to_speech.provider` is `kokoro`. No key is ever returned.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx

from pai.config.models.moonshine_catalog import moonshine_catalog
from pai.config.models.voice import STTProviderName, TTSProviderName, VoiceConfig
from pai.voice.providers.local_models import MOONSHINE_FOLDER

_PROBE_TIMEOUT = 3.0
_HTTP_OK = 200


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _local_model(models_dir: str, kind: str, name: str, target: Path, ready: bool) -> dict[str, Any]:
    size: int | None = None
    if ready:
        try:
            size = _dir_size(target) if target.is_dir() else target.stat().st_size
        except OSError:
            size = None
    return {"engine": kind, "model": name, "downloaded": ready, "size_bytes": size}


def local_models(config: VoiceConfig) -> list[dict[str, Any]]:
    root = Path(config.local_models.directory)
    out: list[dict[str, Any]] = []
    if _provider(config.speech_to_text.provider) in ("vosk", "auto"):
        name = config.speech_to_text.vosk.model
        t = root / name
        out.append(_local_model(str(root), "vosk", name, t, (t / "am").exists() or (t / "conf").exists()))
    if config.speech_to_text.provider is STTProviderName.MOONSHINE:
        name = config.speech_to_text.moonshine.model
        model = moonshine_catalog().listening_model(name)
        files = [root / MOONSHINE_FOLDER / f for f in model.files] if model else []
        t = files[0].parent if files else root / MOONSHINE_FOLDER
        out.append(_local_model(str(root), "moonshine", name, t, bool(files) and all(f.is_file() for f in files)))
    if _provider(config.text_to_speech.provider) in ("piper", "auto"):
        name = config.text_to_speech.piper.voice
        t = root / f"{name}.onnx"
        out.append(_local_model(str(root), "piper", name, t, t.exists() and Path(f"{t}.json").exists()))
    return out


def _provider(value: Any) -> str:
    return str(getattr(value, "value", value))


def _server_root(api_base: str) -> str:
    base = api_base.rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


async def probe_whisper(config: VoiceConfig, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Whether the self-hosted Whisper server answers."""
    w = config.speech_to_text.whisper
    return await _probe_speech_server(w.api_base, w.model, client)


async def probe_kokoro(config: VoiceConfig, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Whether the self-hosted Kokoro server answers."""
    k = config.text_to_speech.kokoro
    return await _probe_speech_server(k.api_base, k.model, client)


async def _probe_speech_server(api_base: str, model: str, client: httpx.AsyncClient | None) -> dict[str, Any]:
    url = f"{_server_root(api_base)}/health"
    own = client is None
    client = client or httpx.AsyncClient()
    started = time.perf_counter()
    try:
        r = await client.get(url, timeout=_PROBE_TIMEOUT)
        ok = r.status_code == _HTTP_OK
        return {
            "url": _server_root(api_base),
            "model": model,
            "reachable": ok,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": None if ok else f"HTTP {r.status_code}",
        }
    except httpx.HTTPError as exc:
        return {
            "url": _server_root(api_base),
            "model": model,
            "reachable": False,
            "latency_ms": None,
            "error": f"{type(exc).__name__}: {exc}"[:200],
        }
    finally:
        if own:
            await client.aclose()


async def voice_health(service: Any, config: VoiceConfig, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    stt = _provider(config.speech_to_text.provider)
    tts = _provider(config.text_to_speech.provider)
    out: dict[str, Any] = {
        "enabled": config.enabled,
        "available": bool(service is not None and service.available),
        "reason": ""
        if service is not None and service.available
        else (service.unavailable_reason if service is not None else "voice is not configured"),
        "stt": stt,
        "tts": tts,
        "active_sessions": service.active_sessions if service is not None else 0,
        "max_sessions_per_user": config.limits.max_sessions_per_user,
        "partial_captions": bool(
            service is not None and getattr(getattr(service, "stt", None), "supports_partials", False)
        ),
        "local_models": local_models(config),
        "whisper_server": await probe_whisper(config, client) if stt == "whisper_server" else None,
        "kokoro_server": await probe_kokoro(config, client) if tts == TTSProviderName.KOKORO else None,
    }
    servers = [s for s in (out["whisper_server"], out["kokoro_server"]) if s is not None]
    out["ok"] = out["available"] and all(s["reachable"] for s in servers)
    return out

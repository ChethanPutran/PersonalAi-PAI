"""Voice health for the admin Resources page: which engines are chosen, whether they can work, how loaded voice is.

Read-only. The only outbound call is one short GET to the self-hosted Whisper server's own `/health` (the URL the
admin configured in `voice.speech_to_text.whisper.api_base`), and only when `voice.speech_to_text.provider` is `whisper_server`. No key is ever returned.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx

from pai.config.models.voice import VoiceConfig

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
    w = config.speech_to_text.whisper
    url = f"{_server_root(w.api_base)}/health"
    own = client is None
    client = client or httpx.AsyncClient()
    started = time.perf_counter()
    try:
        r = await client.get(url, timeout=_PROBE_TIMEOUT)
        ok = r.status_code == _HTTP_OK
        return {
            "url": _server_root(w.api_base),
            "model": w.model,
            "reachable": ok,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": None if ok else f"HTTP {r.status_code}",
        }
    except httpx.HTTPError as exc:
        return {
            "url": _server_root(w.api_base),
            "model": w.model,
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
    }
    out["ok"] = out["available"] and (out["whisper_server"] is None or out["whisper_server"]["reachable"])
    return out

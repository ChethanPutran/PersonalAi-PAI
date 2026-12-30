"""A user's own assistant voice: what they may pick, where it is saved, and a short sample to hear it.

* The voices on offer depend on the active text-to-speech engine: Piper (the catalog in ``config/models/voice_catalog.py``),
  eSpeak, or OpenAI. Engines with no list (AIRouter, fake) offer no choice: everyone hears the configured voice.
* The choice is saved on the user (``users.voice_prefs``: ``{"voice": "<id>"}``) and applied when a voice session starts.
  A saved value that is no longer on offer is ignored, never an error.
* A sample is only offered for the free local engines (Piper, eSpeak): playing a paid engine's voice would cost money per click.
"""

from __future__ import annotations

import io
import time
import wave
from typing import Any

from pai.config.models.voice_catalog import (
    espeak_voice_choices,
    kokoro_voice_choices,
    openai_voice_choices,
    piper_voice_choices,
)

SAMPLE_TEXT = "Hi, this is how I sound. How can I help you today?"
_MAX_TRACKED_USERS = 2000  # above this many users the table is pruned
_FORGET_AFTER_SECONDS = 3600  # users idle this long are dropped when pruning
_SAMPLE_GAP_SECONDS = 1.5  # one sample per user per this long
_last_sample: dict[str, float] = {}


def engine_of(service: Any) -> str:
    tts = getattr(service, "tts", None)
    return str(getattr(tts, "name", "") or "")


def default_voice(service: Any) -> str:
    cfg = service.config.text_to_speech
    voices: dict[str, str] = {
        "kokoro": cfg.kokoro.voice,
        "piper": cfg.piper.voice,
        "espeak": cfg.espeak.voice,
        "openai": cfg.openai.voice,
    }
    return voices.get(engine_of(service), "")


def choices(service: Any) -> list[dict[str, Any]]:
    """[{value, label, installed}] the user may pick from ([] = no choice). The server's own voice is always listed first."""
    engine = engine_of(service)
    cfg = service.config.text_to_speech
    if not cfg.user_can_choose_voice:
        return []
    base = {
        "kokoro": kokoro_voice_choices,
        "piper": piper_voice_choices,
        "espeak": espeak_voice_choices,
        "openai": openai_voice_choices,
    }.get(engine)
    if base is None:
        return []
    out: list[dict[str, Any]] = [dict(c) for c in base()]
    default = default_voice(service)
    if default and default not in {c["value"] for c in out}:
        out.insert(0, {"value": default, "label": f"Server default ({default})"})
    tts = service.tts
    for c in out:
        c["installed"] = bool(tts.is_installed(c["value"])) if hasattr(tts, "is_installed") else True
    return out


def allowed(service: Any) -> set[str]:
    return {c["value"] for c in choices(service)}


def usable_choice(service: Any, saved: str | None) -> str | None:
    """The saved voice when it is still on offer, else None (= use the server's voice)."""
    return saved if saved and saved in allowed(service) else None


def describe(service: Any, saved: str | None) -> dict[str, Any]:
    engine = engine_of(service)
    options = choices(service)
    current = usable_choice(service, saved) or default_voice(service)
    tts = service.tts
    status = tts.status(current) if hasattr(tts, "status") and current else "ready"
    return {
        "engine": engine,
        "can_choose": bool(options),
        "default": default_voice(service),
        "current": current,
        "chosen": usable_choice(service, saved),
        "status": status,
        "voices": options,
        "preview": engine in ("kokoro", "piper", "espeak"),
    }


def too_soon(user_id: str) -> bool:
    now = time.monotonic()
    if now - _last_sample.get(user_id, -1e9) < _SAMPLE_GAP_SECONDS:
        return True
    _last_sample[user_id] = now
    if len(_last_sample) > _MAX_TRACKED_USERS:  # forget old users
        for k in [k for k, t in _last_sample.items() if now - t > _FORGET_AFTER_SECONDS]:
            _last_sample.pop(k, None)
    return False


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()

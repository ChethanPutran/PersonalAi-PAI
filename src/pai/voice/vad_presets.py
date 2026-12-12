"""Per-user voice tuning: two plain choices that adjust the server's VAD settings for ONE session.

* ``sensitivity`` — how easily the microphone counts as speech (``high`` for a quiet voice or far mic, ``low`` for a noisy room).
* ``pause`` — how long a silence ends your turn (``quick`` answers sooner, ``relaxed`` waits for slow talkers).

The admin's ``voice.vad`` section is the BASE; a choice only scales it and stays inside the field limits, so a user can never
switch detection off or push it to absurd values. ``normal`` leaves the base untouched.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Optional

from pai.config.models.voice import VADConfig


class VadSensitivity(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class VadPause(StrEnum):
    QUICK = "quick"
    NORMAL = "normal"
    RELAXED = "relaxed"


# (energy_threshold factor, noise_margin factor): lower factors hear quieter speech.
_SENSITIVITY = {VadSensitivity.LOW: (1.6, 1.4), VadSensitivity.NORMAL: (1.0, 1.0), VadSensitivity.HIGH: (0.6, 0.75)}
_PAUSE = {VadPause.QUICK: 0.65, VadPause.NORMAL: 1.0, VadPause.RELAXED: 1.6}


def tuned_vad(base: VADConfig, sensitivity: Optional[VadSensitivity] = None, pause: Optional[VadPause] = None) -> VADConfig:
    """A copy of ``base`` with the user's choices applied (None = keep the base)."""
    sens = _SENSITIVITY[sensitivity or VadSensitivity.NORMAL]
    factor = _PAUSE[pause or VadPause.NORMAL]
    return base.model_copy(update={
        "energy_threshold": base.energy_threshold * sens[0],
        "noise_margin": max(1.05, base.noise_margin * sens[1]),
        "end_silence_ms": max(200, int(round(base.end_silence_ms * factor))),
    })

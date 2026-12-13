"""Errors raised by voice providers."""

from __future__ import annotations

from concurrent.futures import Future
from typing import Any

from pai.common.provider import ProviderError


class VoiceProviderError(ProviderError):
    """A provider call failed (network, upstream error status, bad audio...)."""


class VoiceConfigurationError(VoiceProviderError):
    """The voice configuration cannot be used (e.g. a required API key is missing)."""


class VoiceModelPending(VoiceConfigurationError):
    """A local model is being downloaded in the background; voice becomes available when ``future`` finishes."""

    def __init__(self, message: str, future: Future[Any]) -> None:
        super().__init__(message)
        self.future = future

"""Errors raised by voice providers."""

from __future__ import annotations

from concurrent.futures import Future
from typing import Any

from pai.common.provider import ProviderError


class VoiceProviderError(ProviderError):
    """A provider call failed (network, upstream error status, bad audio...)."""


class VoiceConfigurationError(VoiceProviderError):
    """The voice configuration cannot be used (e.g. a required API key is missing)."""


class VoiceKeyMissingError(VoiceConfigurationError):
    """An engine needs an API key that is not set. ``env_var`` names the environment variable (never a value)."""

    def __init__(self, message: str, env_var: str) -> None:
        super().__init__(message)
        self.env_var = env_var


class VoiceModelPending(VoiceConfigurationError):
    """A local model is being downloaded in the background; voice becomes available when ``future`` finishes."""

    def __init__(self, message: str, future: Future[Any]) -> None:
        super().__init__(message)
        self.future = future

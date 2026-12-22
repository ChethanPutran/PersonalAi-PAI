"""Settings for the prompt registry and the prompt guard (the ``prompts:`` section).

``PromptRegistryConfig`` lives in the standalone ``pai-prompts`` package (``pai_prompts.config``) next to the registry it
configures; it is re-exported here so the config schema keeps one import path.
"""

from enum import StrEnum

from pydantic import BaseModel

from pai_prompts.config import PromptRegistryConfig

__all__ = ["PromptGuardMode", "PromptRegistryConfig", "PromptsConfig", "PromptsGuardConfig"]


class PromptGuardMode(StrEnum):
    OFF = "off"
    WARN = "warn"
    SANITIZE = "sanitize"
    REJECT = "reject"


class PromptsGuardConfig(BaseModel):
    request_mode: PromptGuardMode = PromptGuardMode.WARN
    response_mode: PromptGuardMode = PromptGuardMode.SANITIZE
    fallback_reply: str = "Okay — I've handled that for you. Let me know if you'd like anything else."
    redact_secrets: bool = True
    strip_tool_calls: bool = True
    detect_jailbreak_success: bool = True


class PromptsConfig(BaseModel):
    registry: PromptRegistryConfig = PromptRegistryConfig()
    track_usage: bool = True
    guard_enabled: bool = True
    guard: PromptsGuardConfig = PromptsGuardConfig()

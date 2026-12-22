"""Settings for the prompt registry.

``PromptRegistryConfig`` is a plain pydantic model, so an application can embed it in its own configuration schema (PAI
re-exports it from ``pai.config.models.prompts`` as the ``prompts.registry`` section).
"""

from __future__ import annotations

from pydantic import BaseModel


class PromptRegistryConfig(BaseModel):
    """Where the templates live and how versions are picked."""

    root: str = "./prompts"
    frozen: bool = True
    override_versions: dict[str, str] = {}

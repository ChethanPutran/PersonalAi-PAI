"""pai-prompts: versioned Jinja2 prompt templates loaded from a folder, plus a deterministic prompt shrinker.

``PromptRegistryConfig`` is imported eagerly (pydantic only), the registry lazily: a tool that only validates
configuration does not need Jinja2 installed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pai_prompts.config import PromptRegistryConfig

if TYPE_CHECKING:
    from pai_prompts.registry import PromptRegistry, PromptTemplate

__all__ = ["PromptRegistry", "PromptRegistryConfig", "PromptTemplate"]

_LAZY = {"PromptRegistry", "PromptTemplate"}


def __getattr__(name: str) -> Any:
    """Load the registry module on first use of one of its names (PEP 562)."""
    if name in _LAZY:
        from pai_prompts import registry

        return getattr(registry, name)
    raise AttributeError(f"module 'pai_prompts' has no attribute {name!r}")

"""The prompt registry, kept importable at its documented PAI path.

The registry lives in the standalone ``pai-prompts`` package (``pai_prompts.registry``, design PAI-FND-009). PAI code
imports it from there; this module re-exports it so ``pai.prompts.registry.PromptRegistry`` (the path the docs and many
tests use) keeps working.
"""

from pai_prompts.config import PromptRegistryConfig
from pai_prompts.registry import PromptRegistry, PromptTemplate

__all__ = ["PromptRegistry", "PromptRegistryConfig", "PromptTemplate"]

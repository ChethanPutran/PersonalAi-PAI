"""Which plan steps are model calls (so they can be stopped when a sibling step has already failed).

A failed step makes its dependents skip, but an independent step that is a model call keeps running and burns tokens
and seconds for a plan that is already lost. These are the capabilities that spend their time in a model call. Device
and server actions (files, transfers, shell) are NOT in this list: stopping one half way is not harmless.
"""

from __future__ import annotations

LLM_TASK_PREFIXES = (
    "llm_reason",
    "llm.",
    "text.",
    "image.describe",
    "document.summarize",
    "document.ask",
    "document.generate_",
    "research.",
)


def is_llm_task(capability: str) -> bool:
    return bool(capability) and capability.startswith(LLM_TASK_PREFIXES)


__all__ = ["LLM_TASK_PREFIXES", "is_llm_task"]

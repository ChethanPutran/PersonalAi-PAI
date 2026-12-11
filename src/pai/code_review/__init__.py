"""Code review: a resumable, model-driven review of a codebase (design: design_docs/07_observability/code_review.md, PAI-OBS-008).

The modules here (models, files, chunker, parse, prompts, checks, store, report, llm, verify, engine) know nothing about the PAI
runtime, so the same engine can review any repository. ``service`` and the dev routes are the only PAI-specific wiring.
"""
from .engine import ReviewEngine
from .llm import LLM, HttpLLM, LLMError
from .models import Finding, Progress, ReviewConfig, ReviewError, parse_config
from .store import RunStore

__all__ = ["ReviewEngine", "LLM", "HttpLLM", "LLMError", "Finding", "Progress", "ReviewConfig", "ReviewError", "parse_config", "RunStore"]

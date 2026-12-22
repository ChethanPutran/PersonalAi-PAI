"""pai-code-review: a resumable, model-driven review of any codebase.

Discover files, split them into chunks (``ast`` for Python), review each chunk with a model, drop findings whose quoted
code is not in the file, check each survivor against its whole function and other uses, and write ``report.md``,
``report.json`` and ``issues.md``. Standard library only; it imports nothing from the application that embeds it. Plug in
any ``LLM`` (``async complete(system, user, *, max_tokens) -> str``) and, optionally, a ``Verifier``. ``HttpLLM`` talks to
any OpenAI-compatible server; ``pai-code-review run|resume|report`` is the terminal command.
"""

from .engine import ReviewEngine
from .llm import LLM, HttpLLM, LLMError
from .models import Finding, Progress, ReviewConfig, ReviewError, parse_config
from .store import RunStore

__all__ = [
    "LLM",
    "Finding",
    "HttpLLM",
    "LLMError",
    "Progress",
    "ReviewConfig",
    "ReviewEngine",
    "ReviewError",
    "RunStore",
    "parse_config",
]

"""pai-trace: request tracing (spans written to a JSONL trace store, secrets redacted) and loguru logging setup.

Standalone: it imports nothing from the PAI backend. An application states its own rules with
``sensitive.set_defaults`` / ``sensitive.register``, ``redact.add_pattern`` and ``code_refs.configure_code_roots``.
"""

from pai_trace.events import EventKind, TraceEvent, TraceSummary
from pai_trace.store import TraceStore
from pai_trace.tracer import (
    NoOpSpan,
    Span,
    Tracer,
    TraceSession,
    get_tracer,
    set_tracer,
)

__version__ = "0.1.0"

__all__ = [
    "EventKind",
    "NoOpSpan",
    "Span",
    "TraceEvent",
    "TraceSession",
    "TraceStore",
    "TraceSummary",
    "Tracer",
    "__version__",
    "get_tracer",
    "set_tracer",
]

"""PAI observability: PAI-specific views, health and resource figures on top of the standalone ``pai-trace`` package.

The tracer, trace store, redaction and logging setup live in ``pai_trace`` (``packages/pai-trace``); import them from
there. Importing this package applies PAI's tracing rules (``profile.install_pai_tracing``); the names below are
re-exported for code that imports them from ``pai.observability``.
"""

from pai.observability.profile import install_pai_tracing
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

install_pai_tracing()

__all__ = [
    "EventKind",
    "NoOpSpan",
    "Span",
    "TraceEvent",
    "TraceSession",
    "TraceStore",
    "TraceSummary",
    "Tracer",
    "get_tracer",
    "install_pai_tracing",
    "set_tracer",
]

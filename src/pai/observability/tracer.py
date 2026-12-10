from __future__ import annotations

import time
import uuid
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

from pai.common.enums.llm import LLMModel, LLMProviderName
from pai.observability.events import EventKind, TraceEvent
from pai.observability.redact import redact, truncate
from pai.observability.sensitive import mask_parameters, mask_result
from pai.observability.store import TraceStore


_current: ContextVar[Optional["_Ctx"]] = ContextVar("pai_trace", default=None)


def current_trace_id() -> Optional[str]:
    """The id of the trace (one goal/request) the running code belongs to, if any."""
    ctx = _current.get()
    return ctx.trace_id if ctx is not None else None


def current_span_id() -> Optional[str]:
    """The id of the span the running code is inside (None outside a trace)."""
    ctx = _current.get()
    return ctx.span_id if ctx is not None else None


class _Ctx:
    __slots__ = ("trace_id", "span_id")
    def __init__(self, trace_id: str, span_id: str):
        self.trace_id = trace_id
        self.span_id = span_id


class NoOpSpan:
    """Silently discards all calls. Returned when tracing is disabled.

    Implements the union of `TraceSession`'s and `Span`'s public
    methods so that `start_trace()` and `span()` can both return
    `NoOpSpan` in the disabled path without breaking the type contract
    at any call site.
    """

    # Span-level operations
    def set_attribute(self, _key: str, _value: Any) -> None:
        pass

    def set_error(self, _error: str) -> None:
        pass

    # TraceSession-level operation
    def set_status(self, _status: str) -> None:
        pass

    # Context-manager protocol
    def __enter__(self) -> "NoOpSpan":
        return self

    def __exit__(self, *_args: Any) -> None:
        pass

    async def __aenter__(self) -> "NoOpSpan":
        return self

    async def __aexit__(self, *_args: Any) -> None:
        pass


def _clip(store: Optional[TraceStore], trace_id: Optional[str], value: Any, max_len: int = 4000) -> Any:
    """redact + truncate; the full text of a cut string is kept in the store so the viewer can show it complete."""
    value = redact(value)
    spill = (lambda text: store.put_blob(trace_id, text)) if store is not None and trace_id else None
    return truncate(value, max_len, spill)


def _plain(value: Any) -> str:
    """An enum member (or anything else) as the plain str it stands for."""
    return str(getattr(value, "value", value))


class Span:
    """Span within an active trace. Silently no-ops if no trace is active."""

    def __init__(self, store: TraceStore, name: str, attributes: Dict[str, Any]):
        self.store = store
        self.name = name
        self.attributes = dict(attributes)
        self.span_id = uuid.uuid4().hex[:16]
        self.parent_span_id: Optional[str] = None
        self._t0 = 0.0
        self._token = None
        self._error: Optional[str] = None
        self._noop = False

    def __enter__(self) -> "Span":
        parent = _current.get()
        if parent is None:
            self._noop = True
            self._t0 = time.time()
            return self

        self.parent_span_id = parent.span_id
        self._t0 = time.time()
        self._token = _current.set(_Ctx(parent.trace_id, self.span_id))

        self.store.append(TraceEvent(
            trace_id=parent.trace_id,
            span_id=self.span_id,
            parent_span_id=self.parent_span_id,
            kind=EventKind.SPAN_START.value,
            name=self.name,
            timestamp=self._t0,
            attributes=_clip(self.store, parent.trace_id, self.attributes),
        ))
        return self

    def __exit__(self, exc_type, exc_val, _tb) -> None:
        if self._noop:
            return
        parent = _current.get()
        duration_ms = (time.time() - self._t0) * 1000
        if exc_val is not None:
            self._error = f"{exc_type.__name__}: {exc_val}"

        self.store.append(TraceEvent(
            trace_id=parent.trace_id if parent else "?",
            span_id=self.span_id,
            parent_span_id=self.parent_span_id,
            kind=EventKind.SPAN_END.value,
            name=self.name,
            timestamp=time.time(),
            duration_ms=duration_ms,
            attributes=_clip(self.store, parent.trace_id if parent else None, self.attributes),
            error=self._error,
        ))
        if self._token is not None:
            _current.reset(self._token)

    def set_attribute(self, k: str, v: Any) -> None:
        ctx = _current.get()
        self.attributes[k] = _clip(self.store, ctx.trace_id if ctx else None, v)

    def set_error(self, error: str) -> None:
        self._error = error

    async def __aenter__(self) -> "Span":
        return self.__enter__()

    async def __aexit__(self, et, ev, tb) -> None:
        self.__exit__(et, ev, tb)


class TraceSession:
    def __init__(self, store: TraceStore, trace_id: str, name: str, attributes: Dict[str, Any]):
        self.store = store
        self.trace_id = trace_id
        self.name = name
        self.attributes = dict(attributes)
        self._t0 = 0.0
        self._token = None
        self._status = "completed"
        self._error: Optional[str] = None

    def __enter__(self) -> "TraceSession":
        self._t0 = time.time()
        self._token = _current.set(_Ctx(self.trace_id, "root"))
        self.store.append(TraceEvent(
            trace_id=self.trace_id,
            span_id="root",
            parent_span_id=None,
            kind=EventKind.TRACE_START.value,
            name=self.name,
            timestamp=self._t0,
            attributes=_clip(self.store, self.trace_id, self.attributes),
        ))
        return self

    def __exit__(self, exc_type, exc_val, _tb) -> None:
        duration_ms = (time.time() - self._t0) * 1000
        if exc_val is not None:
            self._status = "failed"
            self._error = f"{exc_type.__name__}: {exc_val}"
            self.store.append(TraceEvent(
                trace_id=self.trace_id, span_id="root", parent_span_id=None,
                kind=EventKind.ERROR.value, name="trace.error",
                timestamp=time.time(), error=self._error,
            ))
        self.store.append(TraceEvent(
            trace_id=self.trace_id, span_id="root", parent_span_id=None,
            kind=EventKind.TRACE_END.value, name=self.name,
            timestamp=time.time(), duration_ms=duration_ms,
            attributes={"status": self._status},
            error=self._error,
        ))
        if self._token is not None:
            _current.reset(self._token)

    def set_status(self, status: str) -> None:
        self._status = status

    async def __aenter__(self): return self.__enter__()
    async def __aexit__(self, et, ev, tb): self.__exit__(et, ev, tb)


class _Resume:
    """Makes `trace_id` the active trace for the code inside, without writing trace.start / trace.end."""

    def __init__(self, trace_id: str, parent_span_id: str):
        self._ctx = _Ctx(trace_id, parent_span_id)
        self._token = None

    def __enter__(self) -> "_Resume":
        self._token = _current.set(self._ctx)
        return self

    def __exit__(self, *_args: Any) -> None:
        if self._token is not None:
            _current.reset(self._token)


def lifecycle_trace_id(kind: str, entity_id: str) -> str:
    """The trace id of something that lives longer than one request (a transfer, a watch, a terminal session, a managed
    server): `<kind>_<id>`, cut to what the trace store accepts as a file name."""
    return "".join(c if c.isalnum() or c in "_-" else "_" for c in f"{kind}_{entity_id}")[:80]


class Tracer:
    def __init__(self, store: Optional[TraceStore] = None):
        self.store = store

    # -------- lifecycle traces (work that spans many requests) --------

    def open_lifecycle(self, trace_id: str, name: str, attributes: Optional[Dict[str, Any]] = None) -> float:
        """Write `trace.start` for something that outlives a request. Returns the start time for `close_lifecycle`."""
        started = time.time()
        if self.store is not None:
            self.store.append(TraceEvent(
                trace_id=trace_id, span_id="root", parent_span_id=None, kind=EventKind.TRACE_START.value, name=name,
                timestamp=started, attributes=_clip(self.store, trace_id, dict(attributes or {}))))
        return started

    def close_lifecycle(self, trace_id: str, name: str, *, status: str = "completed", started_at: Optional[float] = None,
                        error: Optional[str] = None, attributes: Optional[Dict[str, Any]] = None) -> None:
        """Write `trace.end` (`status`: completed | failed | cancelled)."""
        if self.store is None:
            return
        now = time.time()
        attrs = dict(attributes or {}, status=status)
        self.store.append(TraceEvent(
            trace_id=trace_id, span_id="root", parent_span_id=None, kind=EventKind.TRACE_END.value, name=name, timestamp=now,
            duration_ms=(now - started_at) * 1000 if started_at else None,
            attributes=_clip(self.store, trace_id, attrs), error=error))

    def resume(self, trace_id: str, parent_span_id: str = "root") -> "_Resume | NoOpSpan":
        """`with tracer.resume(id):` runs the code inside an existing trace, so `tracer.span(...)` calls nest under it."""
        if self.store is None:
            return NoOpSpan()
        return _Resume(trace_id, parent_span_id)

    # -------- trace --------

    def start_trace(
        self,
        name: str,
        *,
        trace_id: Optional[str] = None,
        attributes: Optional[Dict[str, Any]] = None,
    ) -> TraceSession | NoOpSpan:
        if self.store is None:
            return NoOpSpan()
        return TraceSession(
            self.store, trace_id or uuid.uuid4().hex, name, attributes or {},
        )

    def record_span(
        self, trace_id: str, name: str, *, start: float, end: Optional[float] = None,
        attributes: Optional[Dict[str, Any]] = None, error: Optional[str] = None, parent_span_id: str = "root",
    ) -> None:
        """Record an already finished span under a trace by id, for work that happens outside the request's own
        task (voice speech-to-text before the turn starts, text-to-speech while it streams out)."""
        if self.store is None:
            return
        end = time.time() if end is None else end
        span_id = uuid.uuid4().hex[:16]
        attrs = _clip(self.store, trace_id, dict(attributes or {}))
        self.store.append(TraceEvent(trace_id=trace_id, span_id=span_id, parent_span_id=parent_span_id,
                                     kind=EventKind.SPAN_START.value, name=name, timestamp=start, attributes=attrs))
        self.store.append(TraceEvent(trace_id=trace_id, span_id=span_id, parent_span_id=parent_span_id,
                                     kind=EventKind.SPAN_END.value, name=name, timestamp=end,
                                     duration_ms=max(0.0, (end - start) * 1000), attributes=attrs, error=error))

    # -------- span --------

    def span(self, name: str, **attributes: Any) -> Span | NoOpSpan:
        if self.store is None:
            return NoOpSpan()
        return Span(self.store, name, attributes)

    # -------- llm --------

    def log_llm_call(
        self,
        *,
        provider: LLMProviderName,
        model: LLMModel,
        prompt: str,
        response: Optional[str] = None,
        error: Optional[str] = None,
        duration_ms: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
        prompt_tokens: Optional[int] = None,
        completion_tokens: Optional[int] = None,
        total_tokens: Optional[int] = None,
        cost_usd: Optional[float] = None,
        cost_source: Optional[str] = None,
        route: Optional[str] = None,
        prompt_breakdown: Optional[Dict[str, int]] = None,
    ) -> None:
        if self.store is None:
            return
        ctx = _current.get()
        if ctx is None:
            return

        # Enums are written as their plain string values (never "LLMProviderName.AIROUTER").
        provider, model = _plain(provider), _plain(model)
        attrs: Dict[str, Any] = {
            "provider": provider,
            "model": model,
            "prompt": _clip(self.store, ctx.trace_id, prompt, 6000),
        }
        # Tokens and cost are first-class, flat attributes (queryable/summable per event) rather than
        # buried in `extra`. Absent = not known for this event; cost_usd=None means "no price known".
        for key, value in (("route", route), ("prompt_tokens", prompt_tokens),
                           ("completion_tokens", completion_tokens), ("total_tokens", total_tokens),
                           ("cost_usd", cost_usd), ("cost_source", cost_source),
                           ("prompt_breakdown", prompt_breakdown)):
            if value is not None:
                attrs[key] = value
        if extra:
            attrs.update(_clip(self.store, ctx.trace_id, extra, 2000))
        if response is not None:
            attrs["response"] = _clip(self.store, ctx.trace_id, response, 6000)

        kind = (
            EventKind.LLM_RESPONSE.value
            if response is not None or error is not None
            else EventKind.LLM_REQUEST.value
        )
        self.store.append(TraceEvent(
            trace_id=ctx.trace_id,
            span_id=ctx.span_id,
            parent_span_id=None,
            kind=kind,
            name=f"llm:{provider}:{model}",
            timestamp=time.time(),
            duration_ms=duration_ms,
            attributes=attrs,
            error=error,
        ))

    # -------- tool --------

    def log_tool_call(
        self,
        *,
        capability: str,
        plugin: str,
        device_id: Optional[str] = None,
        parameters: Optional[Dict[str, Any]] = None,
        result: Any = None,
        error: Optional[str] = None,
        duration_ms: Optional[float] = None,
        frame: Optional[Dict[str, Any]] = None,
    ) -> None:
        if self.store is None:
            return
        ctx = _current.get()
        if ctx is None:
            return

        attrs: Dict[str, Any] = {
            "capability": capability,
            "plugin": plugin,
            "device_id": device_id,
            "parameters": _clip(self.store, ctx.trace_id, mask_parameters(capability, parameters or {}), 4000),
        }
        if frame:
            attrs["frame"] = _clip(self.store, ctx.trace_id, frame, 500)
        if error is not None:
            attrs["error_message"] = _clip(self.store, ctx.trace_id, error, 2000)
        if result is not None:
            attrs["result"] = _clip(self.store, ctx.trace_id, mask_result(capability, result), 4000)

        kind = (
            EventKind.TOOL_RESULT.value
            if result is not None or error is not None
            else EventKind.TOOL_CALL.value
        )
        self.store.append(TraceEvent(
            trace_id=ctx.trace_id,
            span_id=ctx.span_id,
            parent_span_id=None,
            kind=kind,
            name=f"tool:{capability}",
            timestamp=time.time(),
            duration_ms=duration_ms,
            attributes=attrs,
            error=error,
        ))


# ---------------- module-level singleton ----------------

_tracer: Tracer = Tracer(store=None)


def set_tracer(t: Tracer) -> None:
    global _tracer
    _tracer = t


def get_tracer() -> Tracer:
    return _tracer
"""The tracer: spans, trace sessions and lifecycle traces, written through the ``TraceStore``."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import OrderedDict
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any

from loguru import logger

from pai.common.enums.llm import LLMModel, LLMProviderName
from pai.observability.code_refs import code_refs, origin_text
from pai.observability.events import EventKind, TraceEvent
from pai.observability.redact import redact, truncate
from pai.observability.sensitive import mask_parameters, mask_result
from pai.observability.store import TraceStore

MAX_WASTE_TRACES = 256
MAX_LOGGED_REPEATS = 500
_current: ContextVar[_Ctx | None] = ContextVar("pai_trace", default=None)


def current_trace_id() -> str | None:
    """The id of the trace (one goal/request) the running code belongs to, if any."""
    ctx = _current.get()
    return ctx.trace_id if ctx is not None else None


def current_span_id() -> str | None:
    """The id of the span the running code is inside (None outside a trace)."""
    ctx = _current.get()
    return ctx.span_id if ctx is not None else None


# (trace id, attribute key) -> (digest of the value, id of the span that wrote it). Bounded: a trace lasts seconds.
_written: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_WRITTEN_MAX = 2048


def _digest(value: Any) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:16]


def _remember(trace_id: str, key: str, digest: str, span_id: str) -> None:
    _written[(trace_id, key)] = (digest, span_id)
    _written.move_to_end((trace_id, key))
    while len(_written) > _WRITTEN_MAX:
        _written.popitem(last=False)


# ---- repeated-value warnings ------------------------------------------------------------------------------------------
# A trace is read by people: the same 3 KB list written by ten spans buries the one fact that matters and, with
# `tracing.tool_results: full`, repeats private output too. Every span/event that is written with a large value
# (>= _repeat_min_bytes) that ANOTHER span of the same trace already holds gets a `trace_warnings` entry, and the root
# `trace.end` totals them. Only digests are kept here, never the values. Exact matches only.
_repeat_min_bytes = 1500  # 0 = off (tracing.warn_repeated_min_bytes)
_content_seen: OrderedDict[tuple[str, str], tuple[str, str, str]] = (
    OrderedDict()
)  # (trace id, digest) -> (span id, span name, key)
_waste: OrderedDict[str, list[int]] = OrderedDict()  # trace id -> [repeated value count, repeated bytes]
_logged_repeats: set[tuple[str, str]] = set()
#: (span name, key) pairs that repeat ON PURPOSE (a reader depends on them): never warned about.
ALLOWED_REPEATS: set[tuple[str, str]] = {("dag.execute", "tasks")}


def configure_repeat_warning(min_bytes: int) -> int:
    """Set the size from which a repeated value is warned about (0 turns the warning off). Returns the value in force."""
    global _repeat_min_bytes
    _repeat_min_bytes = max(0, int(min_bytes))
    return _repeat_min_bytes


def allow_repeat(span_name: str, key: str) -> None:
    """Declare that `span_name` keeps `key` in full although another span holds the same value (a reader needs it)."""
    ALLOWED_REPEATS.add((span_name, key))


def _size_of(value: Any) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, (dict, list, tuple)):
        return len(json.dumps(value, default=str))
    return 0


def _repeat_warnings(trace_id: str | None, span_id: str, name: str, attrs: dict[str, Any]) -> list[dict[str, Any]]:
    """Warnings for the large values in `attrs` that another span of this trace already holds (and remember the rest).

    Values are the ones already redacted and cut for the store, so what is compared is what would be written."""
    if _repeat_min_bytes <= 0 or not trace_id:
        return []
    out: list[dict[str, Any]] = []
    for key, value in attrs.items():
        if key == "trace_warnings" or key.endswith("_same_as_span") or not isinstance(value, (str, dict, list, tuple)):
            continue
        size = _size_of(value)
        if size < _repeat_min_bytes:
            continue
        digest = _digest(value)
        first = _content_seen.get((trace_id, digest))
        if first is None:
            _content_seen[(trace_id, digest)] = (span_id, name, key)
            while len(_content_seen) > _WRITTEN_MAX:
                _content_seen.popitem(last=False)
            continue
        if first[0] == span_id or (name, key) in ALLOWED_REPEATS:
            continue  # the same span (its start and end events), or a repeat a reader needs
        total = _waste.setdefault(trace_id, [0, 0])
        total[0] += 1
        total[1] += size
        while len(_waste) > MAX_WASTE_TRACES:
            _waste.popitem(last=False)
        out.append(
            {
                "code": "repeated_value",
                "key": key,
                "bytes": size,
                "first_seen_in": {"span_id": first[0], "span": first[1], "key": first[2]},
                "hint": "write it once: observability.tracer.set_attribute_once, or record ids instead of a second copy",
            }
        )
        if (name, key) not in _logged_repeats and len(_logged_repeats) < MAX_LOGGED_REPEATS:
            _logged_repeats.add((name, key))
            logger.warning(
                "trace waste: span '{}' writes '{}' ({} bytes) that span '{}' already holds in the same trace; "
                "use set_attribute_once or record ids (logged once per span/key)",
                name,
                key,
                size,
                first[1],
            )
    return out


def _warn_repeats(trace_id: str | None, span_id: str, name: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """`attrs` with a `trace_warnings` entry added when it repeats something (a copy is not needed: attrs is ours)."""
    warnings = _repeat_warnings(trace_id, span_id, name, attrs)
    if warnings:
        attrs["trace_warnings"] = warnings
    return attrs


def _forget(trace_id: str) -> None:
    """Drop what the repeat detector remembers of a finished trace."""
    for table in (_content_seen, _written):
        for k in [k for k in table if k[0] == trace_id]:
            table.pop(k, None)


def set_attribute_once(span: Any, key: str, value: Any) -> bool:
    """`span.set_attribute(key, value)`, unless this trace already holds an IDENTICAL value under `key`: then the span gets
    `<key>_same_as_span` = the id of the span that has it, and the value is not written again. For big values that several
    spans of one trace repeat (the devices of a user, the capabilities of an index, the plan, a model's answer that the
    decomposer also keeps): a trace stays self-contained (the first one is complete) without carrying the same 3 KB many
    times. A changed value is written in full. Returns True when the value was written."""
    ctx = _current.get()
    span_id = getattr(span, "span_id", None)
    if ctx is None or span_id is None:
        span.set_attribute(key, value)
        return True
    digest = _digest(value)
    seen = _written.get((ctx.trace_id, key))
    if seen is not None and seen[0] == digest and seen[1] != span_id:
        span.set_attribute(f"{key}_same_as_span", seen[1])
        return False
    _remember(ctx.trace_id, key, digest, span_id)
    span.set_attribute(key, value)
    return True


class _Ctx:
    __slots__ = ("span_id", "trace_id")

    def __init__(self, trace_id: str, span_id: str) -> None:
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
    def set_status(self, _status: str, **_end: Any) -> None:
        pass

    # Context-manager protocol
    def __enter__(self) -> NoOpSpan:
        return self

    def __exit__(self, *_args: Any) -> None:
        pass

    async def __aenter__(self) -> NoOpSpan:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        pass


def _clip(store: TraceStore | None, trace_id: str | None, value: Any, max_len: int = 4000) -> Any:
    """redact + truncate; the full text of a cut string is kept in the store so the viewer can show it complete."""
    value = redact(value)
    spill = (lambda text: store.put_blob(trace_id, text)) if store is not None and trace_id else None
    return truncate(value, max_len, spill)


def _plain(value: Any) -> str:
    """An enum member (or anything else) as the plain str it stands for."""
    return str(getattr(value, "value", value))


class Span:
    """Span within an active trace. Silently no-ops if no trace is active."""

    def __init__(self, store: TraceStore, name: str, attributes: dict[str, Any]) -> None:
        self.store = store
        self.name = name
        self.attributes = dict(attributes)
        self.span_id = uuid.uuid4().hex[:16]
        self.parent_span_id: str | None = None
        self._t0 = 0.0
        self._token: Token[_Ctx | None] | None = None
        self._error: str | None = None
        self._noop = False

    def __enter__(self) -> Span:
        parent = _current.get()
        if parent is None:
            self._noop = True
            self._t0 = time.time()
            return self

        self.parent_span_id = parent.span_id
        self._t0 = time.time()
        self._token = _current.set(_Ctx(parent.trace_id, self.span_id))

        self.store.append(
            TraceEvent(
                trace_id=parent.trace_id,
                span_id=self.span_id,
                parent_span_id=self.parent_span_id,
                kind=EventKind.SPAN_START.value,
                name=self.name,
                timestamp=self._t0,
                attributes=_clip(self.store, parent.trace_id, self.attributes),
            )
        )
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, _tb: TracebackType | None
    ) -> None:
        if self._noop:
            return
        parent = _current.get()
        duration_ms = (time.time() - self._t0) * 1000
        if exc_val is not None:
            self._error = f"{type(exc_val).__name__}: {exc_val}"
            if "code_refs" not in self.attributes and "code_refs" not in (self.attributes.get("error_detail") or {}):
                refs = code_refs(exc_val)  # where in PAI's source it was raised (admin AI follows this)
                if refs:
                    self.attributes["error_origin"] = origin_text(refs)
                    self.attributes["code_refs"] = refs

        self.store.append(
            TraceEvent(
                trace_id=parent.trace_id if parent else "?",
                span_id=self.span_id,
                parent_span_id=self.parent_span_id,
                kind=EventKind.SPAN_END.value,
                name=self.name,
                timestamp=time.time(),
                duration_ms=duration_ms,
                attributes=_warn_repeats(
                    parent.trace_id if parent else None,
                    self.span_id,
                    self.name,
                    _clip(self.store, parent.trace_id if parent else None, self.attributes),
                ),
                error=self._error,
            )
        )
        if self._token is not None:
            _current.reset(self._token)

    def set_attribute(self, k: str, v: Any) -> None:
        ctx = _current.get()
        self.attributes[k] = _clip(self.store, ctx.trace_id if ctx else None, v)

    def set_error(self, error: str) -> None:
        self._error = error

    async def __aenter__(self) -> Span:
        return self.__enter__()

    async def __aexit__(
        self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.__exit__(et, ev, tb)


class TraceSession:
    def __init__(self, store: TraceStore, trace_id: str, name: str, attributes: dict[str, Any]) -> None:
        self.store = store
        self.trace_id = trace_id
        self.name = name
        self.attributes = dict(attributes)
        self._t0 = 0.0
        self._token: Token[_Ctx | None] | None = None
        self._status = "completed"
        self._error: str | None = None
        self._end_attributes: dict[str, Any] = {}

    def __enter__(self) -> TraceSession:
        self._t0 = time.time()
        self._token = _current.set(_Ctx(self.trace_id, "root"))
        self.store.append(
            TraceEvent(
                trace_id=self.trace_id,
                span_id="root",
                parent_span_id=None,
                kind=EventKind.TRACE_START.value,
                name=self.name,
                timestamp=self._t0,
                attributes=_clip(self.store, self.trace_id, self.attributes),
            )
        )
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, _tb: TracebackType | None
    ) -> None:
        duration_ms = (time.time() - self._t0) * 1000
        if exc_val is not None:
            self._status = "failed"
            self._error = f"{type(exc_val).__name__}: {exc_val}"
            self.store.append(
                TraceEvent(
                    trace_id=self.trace_id,
                    span_id="root",
                    parent_span_id=None,
                    kind=EventKind.ERROR.value,
                    name="trace.error",
                    timestamp=time.time(),
                    error=self._error,
                )
            )
        self.store.append(
            TraceEvent(
                trace_id=self.trace_id,
                span_id="root",
                parent_span_id=None,
                kind=EventKind.TRACE_END.value,
                name=self.name,
                timestamp=time.time(),
                duration_ms=duration_ms,
                attributes=_clip(
                    self.store,
                    self.trace_id,
                    {**self._end_attributes, "status": self._status, **self._repeat_summary()},
                ),
                error=self._error,
            )
        )
        if self._token is not None:
            _current.reset(self._token)

    def _repeat_summary(self) -> dict[str, Any]:
        """How much of this trace is the same large value written again (see `_repeat_warnings`); nothing when none."""
        count, size = _waste.pop(self.trace_id, (0, 0))
        _forget(self.trace_id)
        return {"repeated_value_count": count, "repeated_bytes": size} if count else {}

    def set_status(self, status: str, *, error: str | None = None, **end_attributes: Any) -> None:
        """The trace's outcome. A failed trace should say WHY here (`error`, and e.g. `failed_steps`): the root is what a
        reader (and `/why`) sees first, and "status: failed" alone sends them hunting through every span."""
        self._status = status
        if error and not self._error:
            self._error = str(error)[:500]
        self._end_attributes.update(end_attributes)

    async def __aenter__(self) -> TraceSession:
        return self.__enter__()

    async def __aexit__(
        self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.__exit__(et, ev, tb)


class _Resume:
    """Makes `trace_id` the active trace for the code inside, without writing trace.start / trace.end."""

    def __init__(self, trace_id: str, parent_span_id: str) -> None:
        self._ctx = _Ctx(trace_id, parent_span_id)
        self._token: Token[_Ctx | None] | None = None

    def __enter__(self) -> _Resume:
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
    def __init__(self, store: TraceStore | None = None) -> None:
        self.store = store

    # -------- lifecycle traces (work that spans many requests) --------

    def open_lifecycle(self, trace_id: str, name: str, attributes: dict[str, Any] | None = None) -> float:
        """Write `trace.start` for something that outlives a request. Returns the start time for `close_lifecycle`."""
        started = time.time()
        if self.store is not None:
            self.store.append(
                TraceEvent(
                    trace_id=trace_id,
                    span_id="root",
                    parent_span_id=None,
                    kind=EventKind.TRACE_START.value,
                    name=name,
                    timestamp=started,
                    attributes=_clip(self.store, trace_id, dict(attributes or {})),
                )
            )
        return started

    def close_lifecycle(
        self,
        trace_id: str,
        name: str,
        *,
        status: str = "completed",
        started_at: float | None = None,
        error: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        """Write `trace.end` (`status`: completed | failed | cancelled)."""
        if self.store is None:
            return
        now = time.time()
        attrs = dict(attributes or {}, status=status)
        self.store.append(
            TraceEvent(
                trace_id=trace_id,
                span_id="root",
                parent_span_id=None,
                kind=EventKind.TRACE_END.value,
                name=name,
                timestamp=now,
                duration_ms=(now - started_at) * 1000 if started_at else None,
                attributes=_clip(self.store, trace_id, attrs),
                error=error,
            )
        )

    def resume(self, trace_id: str, parent_span_id: str = "root") -> _Resume | NoOpSpan:
        """`with tracer.resume(id):` runs the code inside an existing trace, so `tracer.span(...)` calls nest under it."""
        if self.store is None:
            return NoOpSpan()
        return _Resume(trace_id, parent_span_id)

    # -------- trace --------

    def start_trace(
        self,
        name: str,
        *,
        trace_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> TraceSession | NoOpSpan:
        if self.store is None:
            return NoOpSpan()
        return TraceSession(
            self.store,
            trace_id or uuid.uuid4().hex,
            name,
            attributes or {},
        )

    def record_span(
        self,
        trace_id: str,
        name: str,
        *,
        start: float,
        end: float | None = None,
        attributes: dict[str, Any] | None = None,
        error: str | None = None,
        parent_span_id: str = "root",
    ) -> None:
        """Record an already finished span under a trace by id, for work that happens outside the request's own
        task (voice speech-to-text before the turn starts, text-to-speech while it streams out)."""
        if self.store is None:
            return
        end = time.time() if end is None else end
        span_id = uuid.uuid4().hex[:16]
        attrs = _clip(self.store, trace_id, dict(attributes or {}))
        self.store.append(
            TraceEvent(
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                kind=EventKind.SPAN_START.value,
                name=name,
                timestamp=start,
                attributes=attrs,
            )
        )
        self.store.append(
            TraceEvent(
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                kind=EventKind.SPAN_END.value,
                name=name,
                timestamp=end,
                duration_ms=max(0.0, (end - start) * 1000),
                attributes=attrs,
                error=error,
            )
        )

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
        response: str | None = None,
        error: str | None = None,
        duration_ms: float | None = None,
        extra: dict[str, Any] | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        cost_usd: float | None = None,
        cost_source: str | None = None,
        route: str | None = None,
        prompt_breakdown: dict[str, int] | None = None,
    ) -> None:
        if self.store is None:
            return
        ctx = _current.get()
        if ctx is None:
            return

        # Enums are written as their plain string values (never "LLMProviderName.AIROUTER").
        provider, model = _plain(provider), _plain(model)
        attrs: dict[str, Any] = {
            "provider": provider,
            "model": model,
            "prompt": _clip(self.store, ctx.trace_id, prompt, 6000),
        }
        # Tokens and cost are first-class, flat attributes (queryable/summable per event) rather than
        # buried in `extra`. Absent = not known for this event; cost_usd=None means "no price known".
        for key, value in (
            ("route", route),
            ("prompt_tokens", prompt_tokens),
            ("completion_tokens", completion_tokens),
            ("total_tokens", total_tokens),
            ("cost_usd", cost_usd),
            ("cost_source", cost_source),
            ("prompt_breakdown", prompt_breakdown),
        ):
            if value is not None:
                attrs[key] = value
        if extra:
            attrs.update(_clip(self.store, ctx.trace_id, extra, 2000))
        if response is not None:
            attrs["response"] = _clip(self.store, ctx.trace_id, response, 6000)
            _remember(
                ctx.trace_id, "response", _digest(response), ctx.span_id
            )  # a span that keeps the same text points here

        kind = (
            EventKind.LLM_RESPONSE.value if response is not None or error is not None else EventKind.LLM_REQUEST.value
        )
        self.store.append(
            TraceEvent(
                trace_id=ctx.trace_id,
                span_id=ctx.span_id,
                parent_span_id=None,
                kind=kind,
                name=f"llm:{provider}:{model}",
                timestamp=time.time(),
                duration_ms=duration_ms,
                attributes=_warn_repeats(ctx.trace_id, ctx.span_id, f"llm:{provider}:{model}", attrs),
                error=error,
            )
        )

    # -------- tool --------

    def log_tool_call(
        self,
        *,
        capability: str,
        plugin: str,
        device_id: str | None = None,
        parameters: dict[str, Any] | None = None,
        result: Any = None,
        error: str | None = None,
        duration_ms: float | None = None,
        frame: dict[str, Any] | None = None,
    ) -> None:
        if self.store is None:
            return
        ctx = _current.get()
        if ctx is None:
            return

        attrs: dict[str, Any] = {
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

        kind = EventKind.TOOL_RESULT.value if result is not None or error is not None else EventKind.TOOL_CALL.value
        self.store.append(
            TraceEvent(
                trace_id=ctx.trace_id,
                span_id=ctx.span_id,
                parent_span_id=None,
                kind=kind,
                name=f"tool:{capability}",
                timestamp=time.time(),
                duration_ms=duration_ms,
                attributes=_warn_repeats(ctx.trace_id, ctx.span_id, f"tool:{capability}", attrs),
                error=error,
            )
        )


# ---------------- module-level singleton ----------------

_tracer: Tracer = Tracer(store=None)


def set_tracer(t: Tracer) -> None:
    global _tracer
    _tracer = t


def get_tracer() -> Tracer:
    return _tracer

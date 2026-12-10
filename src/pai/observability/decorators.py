"""`@traced("component.operation", attrs=..., result=...)`: wrap a sync or async function in a span.

`attrs(*args, **kwargs)` returns the attributes known at call time; `result(out)` returns the ones known from the return value.
Both are best effort (an error in them never breaks the call) and must NOT return content: sizes, counts, ids, kinds only
(see TRACING.md). A failure raised by the function is recorded on the span and re-raised.
"""
from __future__ import annotations

import functools
import inspect
from typing import Any, Callable, Dict, Optional

from pai.observability.tracer import get_tracer

Attrs = Callable[..., Dict[str, Any]]


def _safe(fn: Optional[Callable[..., Dict[str, Any]]], *a: Any, **k: Any) -> Dict[str, Any]:
    if fn is None:
        return {}
    try:
        return dict(fn(*a, **k) or {})
    except Exception:
        return {}


def traced(name: str, *, attrs: Optional[Attrs] = None, result: Optional[Callable[[Any], Dict[str, Any]]] = None):
    def deco(fn):
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def awrapper(*args, **kwargs):
                async with get_tracer().span(name, **_safe(attrs, *args, **kwargs)) as span:
                    out = await fn(*args, **kwargs)
                    for k, v in _safe(result, out).items():
                        span.set_attribute(k, v)
                    return out
            return awrapper

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with get_tracer().span(name, **_safe(attrs, *args, **kwargs)) as span:
                out = fn(*args, **kwargs)
                for k, v in _safe(result, out).items():
                    span.set_attribute(k, v)
                return out
        return wrapper
    return deco

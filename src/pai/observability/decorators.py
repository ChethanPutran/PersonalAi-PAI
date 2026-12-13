"""`@traced("component.operation", attrs=..., result=...)`: wrap a sync or async function in a span.

`attrs(*args, **kwargs)` returns the attributes known at call time; `result(out)` returns the ones known from the return value.
Both are best effort (an error in them never breaks the call) and must NOT return content: sizes, counts, ids, kinds only
(see TRACING.md). A failure raised by the function is recorded on the span and re-raised.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from pai.observability.tracer import get_tracer

Attrs = Callable[..., dict[str, Any]]


def _safe(fn: Callable[..., dict[str, Any]] | None, *a: Any, **k: Any) -> dict[str, Any]:
    if fn is None:
        return {}
    try:
        return dict(fn(*a, **k) or {})
    except Exception:  # noqa: BLE001 - attrs/result callbacks are best effort and never break the call
        return {}


def traced(
    name: str, *, attrs: Attrs | None = None, result: Callable[[Any], dict[str, Any]] | None = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def awrapper(*args: Any, **kwargs: Any) -> Any:
                async with get_tracer().span(name, **_safe(attrs, *args, **kwargs)) as span:
                    out = await fn(*args, **kwargs)
                    for k, v in _safe(result, out).items():
                        span.set_attribute(k, v)
                    return out

            return awrapper

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with get_tracer().span(name, **_safe(attrs, *args, **kwargs)) as span:
                out = fn(*args, **kwargs)
                for k, v in _safe(result, out).items():
                    span.set_attribute(k, v)
                return out

        return wrapper

    return deco

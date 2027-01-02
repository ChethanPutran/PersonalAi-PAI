"""Counts the planner's model calls at the LLM router boundary while a tier scenario runs (PAI-ORCH-031 section 8).

``attach(router)`` wraps the entry points the planner stack and the reply call (``generate_request``, ``generate``,
``stream_request``) on ONE router instance, so production code is untouched. A run opens a ``CallLog`` in a ``ContextVar``: scenarios run
concurrently as asyncio tasks, and each task sees only its own log. Calls made outside a run are not recorded.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pydantic import BaseModel, Field

PLANNER_ROUTE = "planner"


class LLMCall(BaseModel, frozen=True):
    """One model call: which route, what it cost in tokens, how long it took and whether it failed."""

    route: str
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    seconds: float = Field(ge=0)
    failed: bool = False
    usage_known: bool = True  # False: the provider returned no usage, so the token counts are 0 and NOT real


class CallLog:
    """The calls one run made, in order."""

    def __init__(self) -> None:
        self.calls: list[LLMCall] = []

    def of_route(self, route: str) -> list[LLMCall]:
        return [c for c in self.calls if c.route == route]


_CURRENT: ContextVar[CallLog | None] = ContextVar("tier_call_log", default=None)


def current_log() -> CallLog | None:
    """The log of the run this code is part of, or None outside a run."""
    return _CURRENT.get()


@contextmanager
def recording() -> Iterator[CallLog]:
    """Record every metered call made inside the block (and in tasks it starts) into the yielded log."""
    log = CallLog()
    token = _CURRENT.set(log)
    try:
        yield log
    finally:
        _CURRENT.reset(token)


def _record(route: str | None, started: float, response: Any, *, failed: bool) -> None:
    log = _CURRENT.get()
    if log is None:
        return
    usage = getattr(response, "usage", None)
    log.calls.append(
        LLMCall(
            route=route or "default",
            tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
            tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
            seconds=time.monotonic() - started,
            failed=failed,
            usage_known=usage is not None,
        )
    )


def _metered_stream(stream: Any) -> Any:
    """``stream_request`` counted as one call: the piece that carries the usage says what it cost."""

    async def metered(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        started, costed = time.monotonic(), None
        try:
            async for chunk in stream(*args, **kwargs):
                costed = chunk if getattr(chunk, "usage", None) is not None else costed
                yield chunk
        except Exception:
            _record(kwargs.get("route"), started, None, failed=True)
            raise
        _record(kwargs.get("route"), started, costed, failed=False)

    return metered


def attach(router: Any) -> Any:
    """Meter ``router`` (an ``LLMRouter``) in place; returns it. Attaching twice would count each call twice, so it is
    a no-op the second time."""
    if getattr(router, "_tier_metered", False):
        return router
    for name in ("generate_request", "generate"):
        original = getattr(router, name)

        def make(original: Any) -> Any:
            async def metered(*args: Any, **kwargs: Any) -> Any:
                started = time.monotonic()
                try:
                    response = await original(*args, **kwargs)
                except BaseException:
                    _record(kwargs.get("route"), started, None, failed=True)
                    raise
                _record(kwargs.get("route"), started, response, failed=False)
                return response

            return metered

        setattr(router, name, make(original))
    if hasattr(router, "stream_request"):
        router.stream_request = _metered_stream(router.stream_request)
    router._tier_metered = True
    return router

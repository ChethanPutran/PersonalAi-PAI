"""How much text one model call may read: what fits the model and what it gets through in time (PAI-ORCH-047).

A model that reads 2,000 characters a second needs a minute for a text that would fit its window. So the limit follows
two things: the context window of the model behind a route, and its pace on the long prompts it was given lately. Until
there are such prompts, and for a model without a known window, ``DEFAULT_TEXT_CHARS`` holds.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pai.common.enums.llm import LLMRouteName

DEFAULT_TEXT_CHARS = 30_000
#: However slow a model is, it gets this much: less would make a summary worthless.
MIN_TEXT_CHARS = 8_000
#: However fast it is, one call gets no more. About as much as a step may hand on (``planning.large_values``).
MAX_TEXT_CHARS = 250_000
#: Logs and code have about two characters per token, prose about four.
CHARS_PER_TOKEN = 2
#: Instructions, the answer and the safety margin, in tokens.
RESERVED_TOKENS = 2_000
#: A shorter prompt says more about the time the answer took than about reading.
_MEASURED_FROM_CHARS = 8_000
_MEASURED_CALLS = 7


@runtime_checkable
class KnowsTextLimit(Protocol):
    """A model router that knows how much text a route reads in one call."""

    def text_limit(self, route: LLMRouteName) -> int:
        """In characters."""


def text_limit_of(llm: object, route: LLMRouteName) -> int:
    """How many characters one call on ``route`` may read."""
    return llm.text_limit(route) if isinstance(llm, KnowsTextLimit) else DEFAULT_TEXT_CHARS


@dataclass
class _Call:
    alone: bool


@dataclass
class ReadingPace:
    """Characters per second of each model over its latest long prompts, the time for the answer included."""

    _seen: dict[tuple[str, str], deque[float]] = field(default_factory=dict)
    _running: dict[tuple[str, str], list[_Call]] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @contextmanager
    def measured(self, provider: str, model: str, chars: int) -> Iterator[None]:
        """Note how long the call inside takes, if it works.

        Not when it shares the model with another long one: the parts of a long text are read side by side, each then
        takes longer, and the next text would get smaller parts for it."""
        if chars < _MEASURED_FROM_CHARS:
            yield
            return
        with self._lock:
            running = self._running.setdefault((provider, model), [])
            call = _Call(alone=not running)
            for other in running:
                other.alone = False
            running.append(call)
        started = time.perf_counter()
        try:
            yield
        finally:
            with self._lock:
                running.remove(call)
        if call.alone:
            self.record(provider, model, chars, time.perf_counter() - started)

    def record(self, provider: str, model: str, chars: int, seconds: float) -> None:
        """Note one call that worked."""
        if chars < _MEASURED_FROM_CHARS or seconds <= 0:
            return
        with self._lock:
            self._seen.setdefault((provider, model), deque(maxlen=_MEASURED_CALLS)).append(chars / seconds)

    def of(self, provider: str, model: str) -> float | None:
        """The middle one of the latest calls: one that waited behind others, or hit a cache, does not count."""
        with self._lock:
            seen = self._seen.get((provider, model))
            return statistics.median(seen) if seen else None


def chars_within(seconds: float, *, window: int | None, pace: float | None) -> int:
    """The characters a model with this window (tokens) and pace (characters per second) may be given.

    What fits the window always wins, also over ``MIN_TEXT_CHARS``."""
    wanted = DEFAULT_TEXT_CHARS if pace is None else int(seconds * pace)
    limit = min(MAX_TEXT_CHARS, max(MIN_TEXT_CHARS, wanted))
    if window is None:
        return limit
    return max(CHARS_PER_TOKEN, min(limit, (window - RESERVED_TOKENS) * CHARS_PER_TOKEN))

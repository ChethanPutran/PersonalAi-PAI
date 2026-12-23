"""Per-route outcome of recent model calls, for the ``llm_route_failing`` admin alert (ISS-0422).

A model a provider stops serving (AIRouter answered HTTP 404 for a retired model) makes every call on its routes fail,
and the planner and the reply fall back quietly: nothing told the admin. ``LLMRouter`` records each call's outcome
here; the alert check reads ``snapshot`` and fires for a route whose last calls ALL failed. Only provider failures count:
a prompt too large for the window or a user over their limit is not the model's fault. In memory only, so a restart
starts clean; a route whose provider or model changed since its last call is not reported (the new model has not
been tried).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

MAX_ERROR_CHARS = 300


@dataclass
class RouteOutcome:
    """The latest calls of one route: consecutive failures since the last success, and what failed."""

    route: str
    provider: str
    model: str
    consecutive_failures: int = 0
    calls: int = 0
    last_error: str = ""
    last_at: float = 0.0


@dataclass
class RouteHealth:
    """Thread-safe record of each route's recent outcome (a route's state is replaced on every call)."""

    _routes: dict[str, RouteOutcome] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _entry(self, route: str, provider: str, model: str) -> RouteOutcome:
        entry = self._routes.get(route)
        if entry is None or (entry.provider, entry.model) != (provider, model):
            entry = RouteOutcome(route=route, provider=provider, model=model)  # a new model starts with a clean slate
            self._routes[route] = entry
        return entry

    def succeeded(self, route: str, provider: str, model: str, *, now: float | None = None) -> None:
        with self._lock:
            entry = self._entry(route, provider, model)
            entry.consecutive_failures, entry.last_error = 0, ""
            entry.calls += 1
            entry.last_at = time.time() if now is None else now

    def failed(self, route: str, provider: str, model: str, error: str, *, now: float | None = None) -> None:
        with self._lock:
            entry = self._entry(route, provider, model)
            entry.consecutive_failures += 1
            entry.calls += 1
            entry.last_error = " ".join(str(error).split())[:MAX_ERROR_CHARS]
            entry.last_at = time.time() if now is None else now

    def snapshot(self, current: dict[str, tuple[str, str]] | None = None) -> list[RouteOutcome]:
        """Every route's outcome; with ``current`` (route -> (provider, model)), only routes still on what was called."""
        with self._lock:
            entries = [RouteOutcome(**vars(e)) for e in self._routes.values()]
        if current is None:
            return entries
        return [e for e in entries if current.get(e.route) == (e.provider, e.model)]

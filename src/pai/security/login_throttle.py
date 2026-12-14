"""Failed-login throttle: slows password guessing without letting one caller lock another user out.

Two sliding windows are kept in memory: failures per (client address, e-mail) and failures per client address. A
success clears the pair. Unknown accounts count like wrong passwords, so the answer never tells which e-mails exist.
Behind a reverse proxy every caller may share one address: the per-pair limit still applies per e-mail, and the
per-address limit is deliberately roomy. State is per process and lost on restart (a restart only gives a guesser a
fresh window).
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable

MAX_FAILURES_PER_PAIR = 10
MAX_FAILURES_PER_ADDRESS = 40
WINDOW_SECONDS = 300.0
MAX_TRACKED_KEYS = 20_000  # bound the memory a flood of random e-mails can take


class LoginThrottle:
    """Sliding-window counter of failed logins."""

    def __init__(
        self,
        *,
        per_pair: int = MAX_FAILURES_PER_PAIR,
        per_address: int = MAX_FAILURES_PER_ADDRESS,
        window_s: float = WINDOW_SECONDS,
        max_keys: int = MAX_TRACKED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_pair, self._per_address, self._window, self._max_keys = per_pair, per_address, window_s, max_keys
        self._clock = clock
        self._failures: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()

    def _window_of(self, key: tuple[str, str]) -> deque[float]:
        window = self._failures.get(key)
        now = self._clock()
        if window is None:
            window = self._failures[key] = deque()
            while len(self._failures) > self._max_keys:
                self._failures.popitem(last=False)  # oldest key first
        else:
            self._failures.move_to_end(key)
        while window and now - window[0] > self._window:
            window.popleft()
        return window

    def retry_after(self, address: str, email: str) -> int:
        """Seconds until this caller may try again; 0 when it may try now."""
        worst = 0.0
        for key, limit in (((address, email), self._per_pair), ((address, ""), self._per_address)):
            window = self._window_of(key)
            if len(window) >= limit:
                worst = max(worst, self._window - (self._clock() - window[0]))
        return int(worst) + 1 if worst > 0 else 0

    def failed(self, address: str, email: str) -> None:
        now = self._clock()
        self._window_of((address, email)).append(now)
        self._window_of((address, "")).append(now)

    def succeeded(self, address: str, email: str) -> None:
        self._failures.pop((address, email), None)

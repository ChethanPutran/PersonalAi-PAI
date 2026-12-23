"""Failed-login throttle: slows password guessing without letting one caller lock another user out.

Three sliding windows are kept in memory:

* failures per (client address, e-mail): a guesser at one account from one address;
* failures per client address: one address spraying many accounts;
* failures per e-mail from ANY address (ISS-0436): a guesser that rotates addresses, so an account's guessing budget
  is bounded whatever the attacker's address count. Addresses that signed in to that account successfully in the last
  ``known_s`` seconds are exempt from this last limit, so an attacker hammering the owner's account does not lock the
  owner out from the places the owner normally signs in from. The lock lasts at most ``account_window_s``.

A success clears the pair and the account's counter. Unknown accounts count like wrong passwords, so the answer never
tells which e-mails exist. The address comes from ``pai.api.client_address`` (the real client behind a trusted proxy,
ISS-0436). State is per process and lost on restart (a restart only gives a guesser a fresh window).
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable

MAX_FAILURES_PER_PAIR = 10
MAX_FAILURES_PER_ADDRESS = 40
WINDOW_SECONDS = 300.0
MAX_FAILURES_PER_ACCOUNT = 30
ACCOUNT_WINDOW_SECONDS = 3600.0
KNOWN_ADDRESS_SECONDS = 30 * 24 * 3600.0
MAX_TRACKED_KEYS = 20_000  # bound the memory a flood of random e-mails can take
MAX_KNOWN_ADDRESSES = 20_000

_ANY = ""  # the wildcard half of a key: (address, _ANY) = per address, (_ANY, email) = per account


class LoginThrottle:
    """Sliding-window counter of failed logins."""

    def __init__(
        self,
        *,
        per_pair: int = MAX_FAILURES_PER_PAIR,
        per_address: int = MAX_FAILURES_PER_ADDRESS,
        window_s: float = WINDOW_SECONDS,
        per_account: int = MAX_FAILURES_PER_ACCOUNT,
        account_window_s: float = ACCOUNT_WINDOW_SECONDS,
        known_s: float = KNOWN_ADDRESS_SECONDS,
        max_keys: int = MAX_TRACKED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_pair, self._per_address, self._window, self._max_keys = per_pair, per_address, window_s, max_keys
        self._per_account, self._account_window, self._known_s = per_account, account_window_s, known_s
        self._clock = clock
        self._failures: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
        self._known: OrderedDict[tuple[str, str], float] = OrderedDict()  # (address, email) -> last success

    def _window_of(self, key: tuple[str, str], span: float) -> deque[float]:
        window = self._failures.get(key)
        now = self._clock()
        if window is None:
            window = self._failures[key] = deque()
            while len(self._failures) > self._max_keys:
                self._failures.popitem(last=False)  # oldest key first
        else:
            self._failures.move_to_end(key)
        while window and now - window[0] > span:
            window.popleft()
        return window

    def _is_known(self, address: str, email: str) -> bool:
        seen = self._known.get((address, email))
        return seen is not None and self._clock() - seen <= self._known_s

    def retry_after(self, address: str, email: str) -> int:
        """Seconds until this caller may try again; 0 when it may try now."""
        checks: list[tuple[tuple[str, str], int, float]] = [
            ((address, email), self._per_pair, self._window),
            ((address, _ANY), self._per_address, self._window),
        ]
        if email and not self._is_known(address, email):
            checks.append(((_ANY, email), self._per_account, self._account_window))
        worst = 0.0
        for key, limit, span in checks:
            window = self._window_of(key, span)
            if len(window) >= limit:
                worst = max(worst, span - (self._clock() - window[0]))
        return int(worst) + 1 if worst > 0 else 0

    def failed(self, address: str, email: str) -> None:
        now = self._clock()
        self._window_of((address, email), self._window).append(now)
        self._window_of((address, _ANY), self._window).append(now)
        if email:
            self._window_of((_ANY, email), self._account_window).append(now)

    def succeeded(self, address: str, email: str) -> None:
        self._failures.pop((address, email), None)
        self._failures.pop((_ANY, email), None)
        self._known[(address, email)] = self._clock()
        self._known.move_to_end((address, email))
        while len(self._known) > MAX_KNOWN_ADDRESSES:
            self._known.popitem(last=False)

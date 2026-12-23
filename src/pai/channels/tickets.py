"""One-time subscriber tickets (design section 5): the stream WebSocket never takes the login token in its URL.

A ticket is 256 random bits, valid for ``ttl_s`` seconds, bound to one user and one channel, and stored ONLY as a hash,
so a memory dump or a log of the store reveals nothing usable. ``redeem`` consumes it atomically: under concurrent
connections with the same ticket exactly one wins.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from typing import NamedTuple

MAX_OUTSTANDING_PER_USER = 20
MAX_TICKET_LEN = 200


class _Entry(NamedTuple):
    user_id: str
    channel_id: str
    expires: float


class TicketStore:
    def __init__(self, ttl_s: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s = ttl_s
        self._clock = clock
        self._by_hash: dict[str, _Entry] = {}
        self._lock = threading.Lock()  # compare-and-delete must be atomic across tasks and threads

    @staticmethod
    def _hash(ticket: str) -> str:
        return hashlib.sha256(ticket.encode("utf-8")).hexdigest()

    def issue(self, user_id: str, channel_id: str) -> str:
        ticket = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._purge(now)
            mine = [h for h, e in self._by_hash.items() if e.user_id == user_id]
            if len(mine) >= MAX_OUTSTANDING_PER_USER:  # a loop of ticket requests cannot grow the store
                oldest = min(mine, key=lambda h: self._by_hash[h].expires)
                del self._by_hash[oldest]
            self._by_hash[self._hash(ticket)] = _Entry(user_id, channel_id, now + self.ttl_s)
        return ticket

    def redeem(self, ticket: str, channel_id: str) -> str | None:
        """The owner's user id when the ticket is valid and unused for ``channel_id`` (and it is now used up), else None.
        A ticket for another channel is also consumed: presenting it anywhere else burns it."""
        if not isinstance(ticket, str) or not ticket or len(ticket) > MAX_TICKET_LEN:
            return None
        with self._lock:
            entry = self._by_hash.pop(self._hash(ticket), None)
        if entry is None or entry.expires < self._clock() or entry.channel_id != channel_id:
            return None
        return entry.user_id

    def redeem_any(self, ticket: str) -> tuple[str, str] | None:
        """``(user_id, channel_id)`` of a valid, unused ticket (now used up), whatever its channel, else None."""
        if not isinstance(ticket, str) or not ticket or len(ticket) > MAX_TICKET_LEN:
            return None
        with self._lock:
            entry = self._by_hash.pop(self._hash(ticket), None)
        if entry is None or entry.expires < self._clock():
            return None
        return entry.user_id, entry.channel_id

    def revoke_channel(self, channel_id: str) -> None:
        with self._lock:
            for h in [h for h, e in self._by_hash.items() if e.channel_id == channel_id]:
                del self._by_hash[h]

    def _purge(self, now: float) -> None:
        for h in [h for h, e in self._by_hash.items() if e.expires < now]:
            del self._by_hash[h]

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_hash)

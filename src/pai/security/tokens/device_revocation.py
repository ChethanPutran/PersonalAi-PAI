"""A device credential dies with its device (ISS-0015).

A device token is a signed 7-day JWT: nothing in it says the device was deleted since. Two facts decide whether it still
counts, both read from the device registry / database:

* the device must exist and belong to the token's user (the one exception: ``POST /devices/register``, with which a
  freshly enrolled device creates itself, may run for a device that does not exist YET);
* the token must have been issued AFTER the device was last deleted. Deleting a device writes a revocation time
  (``device_revocations``); every token issued at or before it is dead, also if the same device id is registered again
  later. Enrolling the device again mints a token issued after the deletion, which works.

A positive answer is remembered for a short time so a device agent's steady stream of calls does not cost a lookup
each; deleting a device calls :meth:`forget`, so its token stops working at once.
"""
from __future__ import annotations

import time
from typing import Awaitable, Callable, Dict, Optional, Tuple

POSITIVE_TTL_SECONDS = 30.0
MAX_ENTRIES = 2048

#: ``device_id -> (owner user id or None when there is no such device, revoked-at epoch seconds or 0)``
StateOf = Callable[[str], Awaitable[Tuple[Optional[str], int]]]


class DeviceTokenGuard:
    def __init__(self, state_of: StateOf, *, ttl: float = POSITIVE_TTL_SECONDS, max_entries: int = MAX_ENTRIES,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._state_of = state_of
        self._ttl, self._max, self._clock = ttl, max_entries, clock
        self._known: Dict[str, Tuple[str, int, float]] = {}     # device_id -> (owner, revoked_at, valid until)

    async def is_current(self, user_id: str, device_id: str, issued_at: int, *, allow_unregistered: bool = False) -> bool:
        """True while a token issued at ``issued_at`` (epoch seconds) for ``(user_id, device_id)`` may be used.
        Raises whatever the lookup raises: the caller decides what an unavailable check means (the middleware answers
        503, it never lets the call through)."""
        now = self._clock()
        hit = self._known.get(device_id)
        if hit is not None and hit[2] > now:
            owner, revoked_at = hit[0], hit[1]
        else:
            owner, revoked_at = await self._state_of(device_id)
            if owner is not None:                                # only a real device is remembered: a device that
                self._known[device_id] = (owner, revoked_at, now + self._ttl)    # registers next must not look unknown
                while len(self._known) > self._max:
                    self._known.pop(next(iter(self._known)))     # oldest first (dicts keep insertion order)
            else:
                self._known.pop(device_id, None)
        if revoked_at and issued_at <= revoked_at:
            return False                                         # issued before (or when) the device was deleted
        if owner is None:
            return allow_unregistered                            # bootstrap: the enrolled device registers itself
        return owner == user_id

    def forget(self, device_id: str) -> None:
        self._known.pop(device_id, None)

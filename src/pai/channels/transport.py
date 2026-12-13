"""The subscriber side of the ``ws-relay`` transport: one bounded send queue per subscriber (design sections 5 and 6).

A subscriber that cannot keep up must never stall the channel or cost the server unbounded memory. ``push`` never
blocks and never grows past ``capacity``: when full, the OLDEST data is replaced by one ``gap`` frame that says exactly
which sequences were skipped (drop-oldest). State, event and closed frames are never dropped. A subscriber that
overflows ``overflow_limit`` times within ``window_s`` is closed with ``too_slow``.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from typing import Any

from .models import Closed, CloseReason, DataOut, Gap

SubscriberFrameModel = Any  # one of the models in ``SubscriberFrame``


class Subscriber:
    def __init__(
        self,
        user_id: str,
        *,
        capacity: int = 256,
        overflow_limit: int = 5,
        window_s: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        import time

        self.user_id = user_id
        self.capacity = max(8, capacity)
        self.overflow_limit = overflow_limit
        self.window_s = window_s
        self._clock = clock or time.monotonic
        self._q: deque[SubscriberFrameModel] = deque()
        self._wake = asyncio.Event()
        self._overflows: deque[float] = deque()
        self.dropped_frames = 0
        self.closed = False  # a ``closed`` frame was queued: nothing more is accepted
        self.too_slow = False

    # ------------------------------------------------------------ producing (never blocks)
    def push(self, frame: SubscriberFrameModel) -> None:
        if self.closed:
            return
        if isinstance(frame, Closed):
            self.closed = True
            self._q.append(frame)
            self._wake.set()
            return
        if len(self._q) >= self.capacity:
            if self._note_overflow():
                self.close(
                    CloseReason.TOO_SLOW,
                    "you could not keep up with this log, so the connection was closed; open it again to continue",
                )
                self.too_slow = True
                return
            self._make_room()
        self._q.append(frame)
        self._wake.set()

    def close(self, reason: CloseReason, message: str) -> None:
        if self.closed:
            return
        self.push(Closed(reason=reason, message=message))

    def _note_overflow(self) -> bool:
        now = self._clock()
        self._overflows.append(now)
        while self._overflows and now - self._overflows[0] > self.window_s:
            self._overflows.popleft()
        return len(self._overflows) >= self.overflow_limit

    def _make_room(self) -> None:
        """Replace the oldest data frames by ONE gap covering them (merged with a gap already waiting)."""
        lo: int | None = None
        hi = 0
        first_index: int | None = None
        keep: list[SubscriberFrameModel] = []
        target = self.capacity // 2  # free half the queue at once so a burst does not trigger this every push
        removed = 0
        for frame in self._q:
            if removed < target and isinstance(frame, (DataOut, Gap)):
                if isinstance(frame, DataOut):
                    f, t = frame.first_seq, frame.first_seq + len(frame.items) - 1
                    self.dropped_frames += 1
                else:
                    f, t = frame.from_seq, frame.to_seq
                if t >= f:
                    lo = f if lo is None else min(lo, f)
                    hi = max(hi, t)
                if first_index is None:
                    first_index = len(keep)
                removed += 1
                continue
            keep.append(frame)
        if lo is not None:
            keep.insert(first_index or 0, Gap(from_seq=lo, to_seq=hi))
        self._q = deque(keep)

    # ------------------------------------------------------------ consuming
    async def next(self) -> SubscriberFrameModel:
        """The next frame; waits when empty. After a ``closed`` frame was returned the queue stays empty."""
        while not self._q:
            self._wake.clear()
            await self._wake.wait()
        return self._q.popleft()

    def drain(self) -> list[SubscriberFrameModel]:
        out = list(self._q)
        self._q.clear()
        return out

    def __len__(self) -> int:
        return len(self._q)

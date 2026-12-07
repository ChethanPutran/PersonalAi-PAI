"""The server's bounded in-memory ring buffer for one channel (design sections 6, 7 and 7.1).

What it is for: catch-up for a new subscriber and resume for a reconnecting one. It is NOT storage: it lives in memory,
is bounded by items AND bytes (whichever is reached first), and is gone when the channel ends.

Rules (all tested):

* Sequence numbers are assigned here, per **item**, starting at 1, +1 each, never reused. A device never supplies them.
* ``from_seq`` is **inclusive**: the first sequence the reader wants. A reader that has seen up to ``N`` asks for ``N + 1``.
* ``from_seq == 0`` means "the backlog, then live": the last ``backlog`` items (default: everything in the buffer),
  never a gap.
* ``from_seq`` older than the oldest item that is still held yields an exact, inclusive ``(from, to)`` gap and then
  everything that is held. ``from_seq > latest + 1`` is an error (the reader claims to have seen the future).
* ``dropped`` counts (items a device discarded to respect its limits) travel with the next item, so a replay reports
  the same numbers a live subscriber saw.

Not thread safe on purpose: the service serialises access to a channel (one lock per channel, one event loop). The
stored items are the dicts that were appended; callers must not mutate them.
"""
from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .models import MAX_ITEMS_PER_FRAME, DataOut, Gap

DEFAULT_MAX_ITEMS = 1000
DEFAULT_MAX_BYTES = 512 * 1024
DEFAULT_FRAME_BYTES = 64 * 1024


class ItemTooLarge(ValueError):
    """One item is bigger than the whole buffer. Nothing was appended."""


class FutureSequence(ValueError):
    """The reader asked for a sequence beyond ``latest + 1``: it cannot have seen that."""


def item_size(item: Mapping[str, Any]) -> int:
    """Bytes the item occupies on the wire (compact JSON, UTF-8). The one measure used for every byte bound."""
    return len(json.dumps(item, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


@dataclass(frozen=True)
class Entry:
    seq: int
    item: Dict[str, Any]
    size: int
    dropped: int = 0          # items the device discarded just before this one


@dataclass(frozen=True)
class Appended:
    first_seq: Optional[int]  # None when nothing was appended (an empty batch)
    last_seq: Optional[int]
    evicted: int              # entries pushed out to stay within the bounds


@dataclass(frozen=True)
class ReadResult:
    gap: Optional[Tuple[int, int]]   # inclusive (from_seq, to_seq) the reader missed, or None
    entries: List[Entry]
    oldest_seq: int                  # 0 while nothing has ever been appended
    latest_seq: int


class RingBuffer:
    def __init__(self, max_items: int = DEFAULT_MAX_ITEMS, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if max_items < 1 or max_bytes < 1:
            raise ValueError("a ring buffer needs room for at least one item and one byte")
        self.max_items = max_items
        self.max_bytes = max_bytes
        self._entries: Deque[Entry] = deque()
        self._bytes = 0
        self._next_seq = 1
        self._pending_dropped = 0
        self.evicted_total = 0

    # ------------------------------------------------------------------ state
    def __len__(self) -> int:
        return len(self._entries)

    @property
    def size_bytes(self) -> int:
        return self._bytes

    @property
    def oldest_seq(self) -> int:
        return self._entries[0].seq if self._entries else 0

    @property
    def latest_seq(self) -> int:
        return self._next_seq - 1

    # ------------------------------------------------------------------ writing
    def append(self, items: Sequence[Mapping[str, Any]], dropped: int = 0) -> Appended:
        """Append a batch in order and assign sequence numbers. Atomic: if any item is bigger than the whole buffer,
        nothing is appended and the buffer is unchanged."""
        if dropped < 0:
            raise ValueError("dropped cannot be negative")
        sizes = [item_size(i) for i in items]
        if any(s > self.max_bytes for s in sizes):
            raise ItemTooLarge("an item is larger than the ring buffer")
        self._pending_dropped += dropped
        if not items:
            return Appended(None, None, 0)
        first = self._next_seq
        evicted = 0
        for item, size in zip(items, sizes):
            self._entries.append(Entry(self._next_seq, dict(item), size, self._pending_dropped))
            self._pending_dropped = 0
            self._next_seq += 1
            self._bytes += size
            while len(self._entries) > self.max_items or self._bytes > self.max_bytes:
                self._bytes -= self._entries.popleft().size
                evicted += 1
        self.evicted_total += evicted
        return Appended(first, self._next_seq - 1, evicted)

    # ------------------------------------------------------------------ reading
    def read_from(self, from_seq: int, backlog: Optional[int] = None) -> ReadResult:
        if from_seq < 0:
            raise ValueError("from_seq cannot be negative")
        oldest, latest = self.oldest_seq, self.latest_seq
        if from_seq == 0:
            held = list(self._entries)
            if backlog is not None:
                if backlog < 0:
                    raise ValueError("backlog cannot be negative")
                held = held[len(held) - min(backlog, len(held)):]
            return ReadResult(None, held, oldest, latest)
        if from_seq > latest + 1:
            raise FutureSequence(f"from_seq {from_seq} is beyond the latest sequence {latest}")
        if not self._entries:
            # Nothing is held. Either nothing was ever appended (from_seq == 1 == latest + 1: live), or everything was
            # evicted, which cannot happen: eviction always keeps the newest entry.
            return ReadResult(None, [], oldest, latest)
        gap: Optional[Tuple[int, int]] = None
        start = from_seq
        if from_seq < oldest:
            gap = (from_seq, oldest - 1)
            start = oldest
        offset = start - oldest
        held = list(self._entries)[offset:] if start <= latest else []
        return ReadResult(gap, held, oldest, latest)


# ---------------------------------------------------------------------- replay as frames
def replay_frames(result: ReadResult, *, max_items: int = MAX_ITEMS_PER_FRAME,
                  max_bytes: int = DEFAULT_FRAME_BYTES) -> List[Union[Gap, DataOut]]:
    """A replay as wire frames: an optional ``gap`` first, then ``data`` frames cut by item count and by bytes.

    Item *i* of a frame has sequence ``first_seq + i`` (the entries are contiguous, so this always holds). An item
    larger than ``max_bytes`` gets a frame of its own rather than being split or dropped.
    """
    if max_items < 1 or max_bytes < 1:
        raise ValueError("frame limits must be positive")
    frames: List[Union[Gap, DataOut]] = []
    if result.gap is not None:
        frames.append(Gap(from_seq=result.gap[0], to_seq=result.gap[1]))
    chunk: List[Entry] = []
    chunk_bytes = 0

    def flush() -> None:
        nonlocal chunk, chunk_bytes
        if chunk:
            frames.append(DataOut(first_seq=chunk[0].seq, items=[e.item for e in chunk],
                                  dropped=sum(e.dropped for e in chunk)))
        chunk, chunk_bytes = [], 0

    for e in result.entries:
        if chunk and (len(chunk) >= max_items or chunk_bytes + e.size > max_bytes):
            flush()
        chunk.append(e)
        chunk_bytes += e.size
    flush()
    return frames

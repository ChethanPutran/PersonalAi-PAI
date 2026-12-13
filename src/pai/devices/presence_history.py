"""Turn a device's online/offline transitions into intervals and load figures (pure functions, no I/O).

The store keeps only TRANSITIONS (``DevicePresenceEventModel``); everything the admin panel shows (timeline,
uptime %, connections per day, online hours per bucket) is derived here, so it is testable without a database.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Interval:
    status: str  # "online" | "offline"
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        return max(0.0, (self.end - self.start).total_seconds())


def build_intervals(
    events: Iterable[tuple[datetime, str]],
    state_at_start: str | None,
    since: datetime,
    until: datetime,
) -> list[Interval]:
    """Intervals covering [since, until]. ``events`` are (time, status) inside the window, oldest first;
    ``state_at_start`` is the status the window opens in (None = nothing was recorded yet: the history simply
    starts at the first event, no guess is made about the time before it)."""
    since, until = _aware(since), _aware(until)
    out: list[Interval] = []
    state, cursor = state_at_start, since
    for at, status in events:
        at = min(max(_aware(at), since), until)
        if status == state:
            continue
        if state is not None and at > cursor:
            out.append(Interval(state, cursor, at))
        state, cursor = status, at
    if state is not None and until > cursor:
        out.append(Interval(state, cursor, until))
    return out


def summarize(intervals: list[Interval], events: list[tuple[datetime, str]]) -> dict[str, Any]:
    online = [i for i in intervals if i.status == "online"]
    offline = [i for i in intervals if i.status == "offline"]
    online_s = sum(i.seconds for i in online)
    offline_s = sum(i.seconds for i in offline)
    tracked = online_s + offline_s
    return {
        "tracked_seconds": round(tracked, 1),
        "online_seconds": round(online_s, 1),
        "offline_seconds": round(offline_s, 1),
        "uptime_pct": round(100.0 * online_s / tracked, 2) if tracked else None,
        "connections": sum(1 for _, st in events if st == "online"),
        "disconnections": sum(1 for _, st in events if st == "offline"),
        "longest_online_seconds": round(max((i.seconds for i in online), default=0.0), 1),
        "longest_offline_seconds": round(max((i.seconds for i in offline), default=0.0), 1),
    }


def bucketize(intervals: list[Interval], since: datetime, until: datetime, bucket_seconds: int) -> list[dict[str, Any]]:
    """Online seconds per fixed-size bucket (hour / day): the load curve. ``tracked_seconds`` lets a reader
    tell "offline" from "not recorded yet" in the first bucket."""
    since, until = _aware(since), _aware(until)
    step = timedelta(seconds=bucket_seconds)
    buckets: list[dict[str, Any]] = []
    t = since
    while t < until:
        end = min(t + step, until)
        online = tracked = 0.0
        for i in intervals:
            lo, hi = max(i.start, t), min(i.end, end)
            if hi > lo:
                span = (hi - lo).total_seconds()
                tracked += span
                if i.status == "online":
                    online += span
        buckets.append(
            {"start": t.isoformat(), "online_seconds": round(online, 1), "tracked_seconds": round(tracked, 1)}
        )
        t = end
    return buckets

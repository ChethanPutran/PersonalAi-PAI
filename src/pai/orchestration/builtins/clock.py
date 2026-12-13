"""Current time and time-zone conversion (pure; the zone database is the system's ``zoneinfo``)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_HOURS_ON_CLOCK = 12
_LAST_HOUR = 23
_LAST_MINUTE = 59
_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?:\s*([ap]m))?$", re.I)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo((name or "").strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown time zone '{name}'. Use a name such as Asia/Tokyo or Europe/Paris") from None


def _fmt(t: datetime) -> dict[str, Any]:
    return {
        "iso": t.isoformat(timespec="seconds"),
        "display": t.strftime("%A %d %B %Y, %H:%M"),
        "timezone": str(t.tzinfo),
        "abbreviation": t.tzname(),
        "utc_offset": t.strftime("%z"),
    }


def now(tz_name: str | None = None, *, default: str | None = None, at: datetime | None = None) -> dict[str, Any]:
    name = (tz_name or default or "").strip()
    base = at or datetime.now().astimezone()
    return _fmt(base.astimezone(zone(name)) if name else base)


def parse_clock(text: str) -> tuple[int, int]:
    m = _TIME.match((text or "").strip())
    if not m:
        raise ValueError("time must look like 15:00 or 3:00 pm")
    h, mi, ap = int(m[1]), int(m[2]), (m[3] or "").lower()
    if ap:
        if not 1 <= h <= _HOURS_ON_CLOCK:
            raise ValueError("hour must be 1 to 12 with am/pm")
        h = h % _HOURS_ON_CLOCK + (_HOURS_ON_CLOCK if ap == "pm" else 0)
    if not (0 <= h <= _LAST_HOUR and 0 <= mi <= _LAST_MINUTE):
        raise ValueError("that is not a valid time of day")
    return h, mi


def convert(time_text: str, from_tz: str, to_tz: str, *, today: datetime | None = None) -> dict[str, Any]:
    """The clock time ``time_text`` today in ``from_tz``, shown in ``to_tz``."""
    h, mi = parse_clock(time_text)
    src, dst = zone(from_tz), zone(to_tz)
    base = (today or datetime.now(src)).astimezone(src)
    t = base.replace(hour=h, minute=mi, second=0, microsecond=0)
    return {"from": _fmt(t), "to": _fmt(t.astimezone(dst))}

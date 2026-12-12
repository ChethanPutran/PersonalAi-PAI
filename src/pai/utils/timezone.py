"""One configurable timezone for the whole process (``app.timezone``, any IANA name).

``configure_timezone`` points the process clock at it (``TZ`` + ``tzset``), so log lines (loguru, uvicorn access
log, stdlib logging) and every naive ``datetime.now()`` print local time in that zone, whatever the host or
container clock says. Stored timestamps that are timezone-aware UTC stay UTC; only display and "local" times move.
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Kolkata"
_current = DEFAULT_TIMEZONE


def validate_timezone(name: str) -> str:
    """Return ``name`` if it is a known IANA zone, else raise ``ValueError`` (used by the config models)."""
    try:
        ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError(f"unknown timezone {name!r}; use an IANA name such as Asia/Kolkata or UTC") from exc
    return str(name)


def configure_timezone(name: str) -> ZoneInfo:
    """Make ``name`` the process timezone. Safe to call again (settings reload)."""
    global _current
    _current = validate_timezone(name)
    os.environ["TZ"] = _current
    if hasattr(time, "tzset"):                      # not on Windows
        time.tzset()
    return get_tz()


def get_tz() -> ZoneInfo:
    return ZoneInfo(_current)


def timezone_name() -> str:
    return _current


def now() -> datetime:
    """Current time, timezone-aware, in the configured zone."""
    return datetime.now(get_tz())

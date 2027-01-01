"""Dates and times of a script. Every datetime has a zone: the user's, unless the script says otherwise."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from pai.planning.script.errors import limit_error, script_error
from pai.planning.script.models import ScriptClock, ScriptLimits
from pai.planning.script.values import Value, in_zone

#: ``%`` with one of Python's documented letters. Platform extras such as ``%-d`` or ``%999999999Y`` are refused.
_DATE_FORMAT = re.compile(r"(?:[^%]|%[aAwdbBmyYHIMSpfzZjUWcxXGuV%])*", re.DOTALL)
_OTHER_FORMAT = re.compile(
    r"(?:.?[<>=^])?[-+ ]?z?#?0?(?P<width>\d+)?[,_]?(?:\.(?P<precision>\d+))?[a-zA-Z%]?", re.DOTALL
)
_MAX_WIDTH_DIGITS = 4


def date_format_problem(text: str) -> str | None:
    """Why ``text`` cannot be used with ``strftime``, or ``None``."""
    if _DATE_FORMAT.fullmatch(text):
        return None
    return "a date format takes % plus one letter: write %d, not %-d"


def checked_date_format(text: Value, limits: ScriptLimits) -> str:
    """A date format that cannot blow up."""
    if type(text) is not str:
        raise script_error("a date format has to be a text")
    if len(text) > limits.max_format_width:
        raise limit_error("a date format is too long")
    problem = date_format_problem(text)
    if problem:
        raise script_error(problem)
    return text


def format_value(value: Value, spec: str, limits: ScriptLimits) -> str:
    """``format(value, spec)`` for plain values, with bounded width and precision."""
    if isinstance(value, date | time):
        return format(value, checked_date_format(spec, limits))
    if type(value) not in (str, int, float, bool):
        if spec:
            raise TypeError("no format for this kind of value")
        return str(value)
    parts = _OTHER_FORMAT.fullmatch(spec)
    if parts is None:
        raise ValueError("unknown format")
    for digits in (parts["width"], parts["precision"]):
        if digits and (len(digits.lstrip("0")) > _MAX_WIDTH_DIGITS or int(digits) > limits.max_format_width):
            raise limit_error("a format is too wide")
    return format(value, spec)


def now(clock: ScriptClock, tz: Value = None) -> datetime:
    """``datetime.now(tz)``: the start time of the plan."""
    return clock.now() if tz is None else clock.start.astimezone(_zone(tz))


def today(clock: ScriptClock) -> date:
    """``date.today()`` in the user's zone."""
    return clock.now().date()


def _refuse_text(args: Iterable[Value]) -> None:
    """Python builds a date from a text with its raw bytes too (for pickle), without checking day and hour."""
    if any(isinstance(arg, str) for arg in args):
        raise TypeError("a date is made from numbers")


def make_datetime(clock: ScriptClock, *args: Value, **kwargs: Value) -> datetime:
    """``datetime(...)``."""
    _refuse_text((*args, *kwargs.values()))
    return in_zone(datetime(*args, **kwargs), clock.zone)


def make_date(*args: Value, **kwargs: Value) -> date:
    """``date(...)``."""
    _refuse_text((*args, *kwargs.values()))
    return date(*args, **kwargs)


def make_time(*args: Value, **kwargs: Value) -> time:
    """``time(...)``."""
    _refuse_text((*args, *kwargs.values()))
    return time(*args, **kwargs)


def parse_datetime(clock: ScriptClock, limits: ScriptLimits, text: Value, pattern: Value) -> datetime:
    """``datetime.strptime(text, pattern)``."""
    checked = checked_date_format(pattern, limits)
    try:
        return in_zone(datetime.strptime(text, checked), clock.zone)
    except re.error as err:  # the same letter twice
        raise ValueError("not a usable date format") from err


def read_datetime(clock: ScriptClock, text: Value) -> datetime:
    """``datetime.fromisoformat(text)``."""
    return in_zone(datetime.fromisoformat(text), clock.zone)


def combine(clock: ScriptClock, day: Value, moment: Value, tzinfo: Value = None) -> datetime:
    """``datetime.combine(day, time)``."""
    joined = datetime.combine(day, moment)
    return joined.replace(tzinfo=_zone(tzinfo)) if tzinfo is not None else in_zone(joined, clock.zone)


def replace_in_datetime(clock: ScriptClock, value: datetime, *args: Value, **kwargs: Value) -> datetime:
    """``value.replace(...)``; taking the zone away gives the user's zone back."""
    return in_zone(value.replace(*args, **kwargs), clock.zone)


def to_zone(clock: ScriptClock, value: datetime, tz: Value = None) -> datetime:
    """``value.astimezone(tz)``."""
    return value.astimezone(clock.zone if tz is None else _zone(tz))


def named_zone(name: Value) -> ZoneInfo:
    """``ZoneInfo("Asia/Tokyo")``."""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError) as err:  # OSError: the name of a folder of zones, such as "America"
        raise script_error("unknown time zone") from err


def fixed_zone(offset: Value) -> timezone:
    """``timezone(timedelta(hours=9))``."""
    if type(offset) is not timedelta:
        raise TypeError("timezone() takes a timedelta")
    return timezone(offset)


def _zone(value: Value) -> ZoneInfo | timezone:
    if not isinstance(value, ZoneInfo | timezone):
        raise TypeError("not a time zone")
    return value

"""``{{ }}`` in a skill's text, filled by code.

Only a declared parameter, ``today``, ``now``, or one of those two dates plus or minus a number of days. There are no
expressions and no template engine, and a filled value is never read again, so a value holding ``{{ }}`` stays text.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from typing import Any

from pai.skills.models import ParameterValue

TODAY = "today"
NOW = "now"
DATES = frozenset({TODAY, NOW})
MAX_DAYS = 3660

_ANY = re.compile(r"\{\{(.*?)\}\}", re.S)
_INNER = re.compile(r"^\s*(?P<name>[a-z][a-z0-9_]*)\s*(?:(?P<sign>[+-])\s*(?P<days>[a-z][a-z0-9_]*|\d{1,4})\s*)?$")


class PlaceholderError(ValueError):
    """A ``{{ }}`` that cannot be filled; the message is shown to the author or the person running the skill."""


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def problems(value: object, declared: Collection[str]) -> list[str]:
    """Why the placeholders anywhere in ``value`` (text, or JSON holding text) could not be filled."""
    out: list[str] = []
    for text in _strings(value):
        if "{{" in _ANY.sub("", text):
            out.append("a {{ is never closed with }}")
        for inner in _ANY.findall(text):
            match = _INNER.match(inner)
            shown = f"{{{{{inner}}}}}"
            if match is None:
                out.append(f"{shown} is not a parameter, today, now, or a date plus or minus days")
                continue
            name, days = match["name"], match["days"]
            if name not in DATES and name not in declared:
                out.append(f"{shown} uses {name!r}, which is not one of the skill's parameters")
            if days and name not in DATES:
                out.append(f"{shown}: only today and now can have days added or taken away")
            if days and not days.isdigit() and days not in declared:
                out.append(f"{shown} uses {days!r}, which is not one of the skill's parameters")
    return out


def _days(token: str, values: Mapping[str, ParameterValue]) -> int:
    raw = token if token.isdigit() else values.get(token, "")
    try:
        days = int(str(raw))
    except ValueError as err:
        raise PlaceholderError(f"{token} must be a whole number of days, not {raw!r}") from err
    if abs(days) > MAX_DAYS:
        raise PlaceholderError(f"{token} is too many days ({days})")
    return days


def _value_of(inner: str, values: Mapping[str, ParameterValue], now: datetime) -> ParameterValue:
    match = _INNER.match(inner)
    if match is None:
        raise PlaceholderError(f"{{{{{inner}}}}} cannot be filled in")
    name = match["name"]
    if name not in DATES:
        if name not in values:
            raise PlaceholderError(f"{name} has no value")
        return values[name]
    moment = now
    if match["days"]:
        shift = timedelta(days=_days(match["days"], values))
        moment = now + shift if match["sign"] == "+" else now - shift
    return moment.date().isoformat() if name == TODAY else moment.isoformat(timespec="minutes")


def fill_text(text: str, values: Mapping[str, ParameterValue], now: datetime) -> str:
    """``text`` with every placeholder replaced."""
    return _ANY.sub(lambda m: str(_value_of(m[1], values, now)), text)


def fill(value: Any, values: Mapping[str, ParameterValue], now: datetime) -> Any:
    """JSON with every placeholder replaced. A string that is only one placeholder keeps the value's type (7, not "7")."""
    if isinstance(value, str):
        whole = _ANY.fullmatch(value.strip())
        return _value_of(whole[1], values, now) if whole else fill_text(value, values, now)
    if isinstance(value, Mapping):
        return {k: fill(v, values, now) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, values, now) for v in value]
    return value

"""The values a script can hold, what they cost, and the values that are not known.

A script only ever holds plain data (PAI-ORCH-043, L2). Lists, dicts and sets are classes of this module for two reasons:
they can be marked as "not known any more" wherever they are referenced from, and a set keeps the order things were added.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Collection, Iterable, Iterator
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock_time
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import JsonValue

from pai.planning.script.errors import limit_error, script_error
from pai.planning.script.models import Missing, MissingReason, ScriptLimits

# Any: a value of a script is one of the types below; every operation checks the exact type it gets.
Value = Any

BYTES_PER_OPERATION = 256
ENTRIES_PER_OPERATION = 8
TIME_CHECK_EVERY = 256


class ScriptList(list[Value]):
    """A list of the script. ``unknown`` is set when a change to it could not be decided."""

    __slots__ = ("unknown",)

    def __init__(self, items: Iterable[Value] = ()) -> None:
        super().__init__(items)
        self.unknown: Missing | None = None


class ScriptDict(dict[Value, Value]):
    """A dict of the script."""

    __slots__ = ("unknown",)

    def __init__(self, items: Any = ()) -> None:  # Any: whatever ``dict`` takes
        super().__init__(items)
        self.unknown: Missing | None = None


class Record(ScriptDict):
    """A tool result: a dict whose fields can also be read with a dot."""

    __slots__ = ()


class ScriptSet:
    """A set that keeps the order things were added: Python's own order differs between processes."""

    __slots__ = ("items", "unknown")
    __hash__ = None  # type: ignore[assignment]  # like a Python set; the base class declares a method here

    def __init__(self, items: Iterable[Value] = ()) -> None:
        self.items: dict[Value, None] = dict.fromkeys(items)
        self.unknown: Missing | None = None

    def __iter__(self) -> Iterator[Value]:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __contains__(self, item: Value) -> bool:
        return item in self.items

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ScriptSet) and self.items.keys() == other.items.keys()

    def __le__(self, other: ScriptSet) -> bool:
        return self.items.keys() <= _set_operand(other).items.keys()

    def __lt__(self, other: ScriptSet) -> bool:
        return self.items.keys() < _set_operand(other).items.keys()

    def __ge__(self, other: ScriptSet) -> bool:
        return self.items.keys() >= _set_operand(other).items.keys()

    def __gt__(self, other: ScriptSet) -> bool:
        return self.items.keys() > _set_operand(other).items.keys()

    def __repr__(self) -> str:
        return "{" + ", ".join(map(repr, self.items)) + "}" if self.items else "set()"


def _set_operand(value: object) -> ScriptSet:
    if not isinstance(value, ScriptSet):
        raise TypeError("not a set")
    return value


class OpenFile:
    """A file of a device while the script has it open: its text, or what was written to it so far."""

    __slots__ = ("closed", "mode", "text", "unknown")

    def __init__(self, mode: str, text: str = "") -> None:
        self.mode = mode
        self.text = text
        self.closed = False
        self.unknown: Missing | None = None

    def __repr__(self) -> str:
        return "<open file>"


CONTAINERS: tuple[type, ...] = (ScriptList, ScriptDict, Record, ScriptSet)
#: Values that can become unknown while a variable still holds them.
CHANGEABLE: tuple[type, ...] = (*CONTAINERS, OpenFile)
NUMBERS: tuple[type, ...] = (int, float, bool)
TIMES: tuple[type, ...] = (datetime, date, clock_time, timedelta)
ZONES: tuple[type, ...] = (ZoneInfo, timezone)
_FLAT: frozenset[type] = frozenset((type(None), *NUMBERS, *TIMES, *ZONES))


class Meter:
    """Counts what one replay does and stops it at a limit, before something large is made."""

    def __init__(self, limits: ScriptLimits) -> None:
        self.limits = limits
        self._used = 0
        self._next_time_check = TIME_CHECK_EVERY
        self._deadline = time.monotonic() + limits.max_seconds

    def charge(self, operations: int = 1) -> None:
        """Count ``operations`` and stop when there were too many or they took too long."""
        self._used += operations
        if self._used > self.limits.max_operations:
            raise limit_error("the script does too much work")
        if self._used >= self._next_time_check:
            self._next_time_check = self._used + TIME_CHECK_EVERY
            if time.monotonic() > self._deadline:
                raise limit_error("the script takes too long")

    def chars(self, count: int) -> None:
        """Refuse text of ``count`` characters when that is too long for one value."""
        if count > self.limits.max_value_chars:
            raise limit_error("a text gets too long")

    def entries(self, count: int) -> None:
        """Refuse a list, dict or set of ``count`` entries when that is too many for one value."""
        if count > self.limits.max_value_entries:
            raise limit_error("a list gets too long")

    def bits(self, count: int) -> None:
        """Refuse a whole number of ``count`` bits when that is too large."""
        if count > self.limits.max_int_bits:
            raise limit_error("a number gets too large")

    def made(self, value: Value) -> Value:
        """Check and count a value an operation just made (its own size, not that of its entries)."""
        kind = type(value)
        if kind is str:
            self.chars(len(value))
            self.charge(sys.getsizeof(value) // BYTES_PER_OPERATION)
        elif kind is int:
            self.bits(value.bit_length())
        elif kind in CONTAINERS or kind is tuple:
            self.entries(len(value))
            self.charge(len(value) // ENTRIES_PER_OPERATION)
        return value

    def walk(self, value: Value) -> Missing | None:
        """Visit everything inside a value: check its full size, and say whether a part of it is missing.

        Every operation that looks inside a value (compare, sort, turn into text, hash) calls this first. It keeps no
        list of what it saw on purpose: a small value that holds the same list a thousand times over costs the
        operation behind it a thousand visits, so it has to cost that here too.
        """
        if type(value) in _FLAT:
            return None
        found: Missing | None = None
        chars = entries = 0
        open_values: list[tuple[Value, int]] = [(value, 1)]
        while open_values:
            current, depth = open_values.pop()
            kind = type(current)
            if kind is str:
                chars += len(current)
                self.chars(chars)
                continue
            if kind is Missing:
                found = _stronger(found, current)
                continue
            if kind in CONTAINERS and current.unknown is not None:
                found = _stronger(found, current.unknown)
                continue
            if kind not in CONTAINERS and kind is not tuple:
                continue
            if depth > self.limits.max_value_nesting:
                raise limit_error("a value is nested too deeply")
            entries += len(current)
            self.entries(entries)
            self.charge(1 + len(current) // ENTRIES_PER_OPERATION)
            inner: Iterable[Value] = current
            if kind in (ScriptDict, Record):
                inner = [*current.keys(), *current.values()]
            open_values.extend((item, depth + 1) for item in inner)
        self.charge(chars // BYTES_PER_OPERATION)
        return found


def _stronger(first: Missing | None, second: Missing) -> Missing:
    """FAILED wins over PENDING: a value that needs a failed call will never be known."""
    if first is None or (first.reason is MissingReason.PENDING and second.reason is MissingReason.FAILED):
        return second
    return first


def missing_in(values: Iterable[Value]) -> Missing | None:
    """The reason when one of ``values`` itself is missing. Their entries are not looked at."""
    found: Missing | None = None
    for value in map(settled, values):
        if type(value) is Missing:
            found = _stronger(found, value)
    return found


def settled(value: Value) -> Value:
    """``value``, or its reason when it is a list, dict, set or open file that is not known any more."""
    if type(value) in CHANGEABLE and value.unknown is not None:
        return value.unknown
    return value


def forget(value: Value, reason: Missing, *, inside: bool, meter: Meter, kinds: Collection[type] = CHANGEABLE) -> bool:
    """Mark a container as not known, for everybody who holds it.

    Args:
        value: The container; any other value stays as it is.
        reason: Why it is not known.
        inside: Also mark every container in it.
        meter: Counts the work.
        kinds: Mark only containers of these types.

    Returns:
        Whether a part was not known before: it may stand for, or hold, more than can be seen here.
    """
    met_unknown = False
    open_values = [value]
    seen: set[int] = set()
    while open_values:
        current = open_values.pop()
        kind = type(current)
        if kind is Missing:
            met_unknown = True
        if (kind not in CHANGEABLE and kind is not tuple) or id(current) in seen:
            continue
        seen.add(id(current))
        meter.charge()
        if kind is not tuple and current.unknown is not None:
            met_unknown = True
        elif kind in kinds:
            current.unknown = reason
        if inside and kind is not OpenFile:
            meter.charge(len(current) // ENTRIES_PER_OPERATION)
            open_values.extend(current.values() if kind in (ScriptDict, Record) else current)
    return met_unknown


def take_in(value: object, meter: Meter, zone: ZoneInfo, *, records: bool = True) -> Value:
    """Copy plain data into script values, so that a script can change it without touching the original.

    Args:
        value: JSON-like data; datetimes stay, one without a zone gets ``zone``.
        meter: Counts the work.
        zone: The user's time zone.
        records: Dicts become records (a tool result) instead of plain dicts (``json.loads``).
    """
    return _take_in(value, meter, zone, Record if records else ScriptDict, 1)


def _take_in(value: object, meter: Meter, zone: ZoneInfo, dict_type: type[ScriptDict], depth: int) -> Value:
    if depth > meter.limits.max_value_nesting:
        raise limit_error("a value is nested too deeply")
    meter.charge()
    if value is None or isinstance(value, bool | float):
        return value
    if isinstance(value, str):
        return meter.made(str(value))  # an enum member becomes its plain text
    if isinstance(value, int):
        return meter.made(int(value))
    if isinstance(value, datetime):
        return in_zone(value, zone)
    if isinstance(value, date | timedelta):
        return value
    if isinstance(value, dict):
        meter.entries(len(value))
        return dict_type(
            {str(key): _take_in(item, meter, zone, dict_type, depth + 1) for key, item in value.items()},
        )
    if isinstance(value, list | tuple):
        meter.entries(len(value))
        return ScriptList(_take_in(item, meter, zone, dict_type, depth + 1) for item in value)
    raise script_error("a result holds something that is not plain data")


def give_out(value: Value, meter: Meter) -> JsonValue:
    """Turn a script value into plain data for a tool. The caller has walked it: nothing in it is missing."""
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return value  # type: ignore[no-any-return]  # one of the JSON types, checked on this line
    if kind is float:
        if value != value or value in (float("inf"), float("-inf")):
            raise script_error("a number that is infinite or undefined cannot be given to a tool")
        return float(value)
    if kind in (datetime, date, clock_time):
        return str(value.isoformat())
    if kind in (ScriptDict, Record):
        if any(type(key) not in (str, int) for key in value):
            raise script_error("the names in a dict that is given to a tool have to be text")
        return {str(key): give_out(item, meter) for key, item in value.items()}
    if kind in (ScriptList, ScriptSet, tuple, range):
        meter.entries(len(value))
        return [give_out(item, meter) for item in value]
    raise script_error("a tool takes text, numbers, lists, dicts and dates only")


def in_zone(moment: datetime, zone: ZoneInfo) -> datetime:
    """A date without a zone is the user's: two dates of a script can then always be compared."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=zone)

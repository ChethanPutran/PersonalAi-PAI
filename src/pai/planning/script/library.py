"""The functions a script can call and the methods its values have. What is not in a table here does not exist.

Every function says whether it looks inside its arguments. One that does gives no answer as long as an entry is missing;
one that does not (``len``, ``append``, ``zip``) works on a list whose entries are not all known.
"""

from __future__ import annotations

import ast
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import Protocol

from pai.planning.script import dates, patterns
from pai.planning.script.errors import limit_error, script_error
from pai.planning.script.models import CallKey, Missing, MissingReason, ScriptClock
from pai.planning.script.operators import add_in_place, calculate
from pai.planning.script.values import (
    ENTRIES_PER_OPERATION,
    Meter,
    Record,
    ScriptDict,
    ScriptList,
    ScriptSet,
    Value,
    forget,
    missing_in,
    take_in,
)

MAX_JSON_INDENT = 8
#: Largest number of digits ``round`` takes: a float has no more than about 308 on either side of the point.
MAX_ROUND_DIGITS = 400


class Runtime(Protocol):
    """What a function needs from the interpreter."""

    meter: Meter
    clock: ScriptClock

    def call(self, function: Value, args: list[Value]) -> Value:
        """Call a function of the script or of this library (``key=``, ``map``)."""


@dataclass(frozen=True, slots=True)
class Function:
    """A function or a method. ``run`` gets the runtime first, a method its value second."""

    name: str
    run: Callable[..., Value]
    looks_inside: bool = True
    changes: bool = False
    gives_entry: bool = False  # the answer is an entry; a missing one does not mean that nothing was done
    stores: frozenset[int | str] = frozenset()  # arguments that are only put somewhere: a missing one stays a gap
    types: tuple[type, ...] = ()  # what `isinstance` takes this name for

    def __repr__(self) -> str:
        return f"<{self.name}>"


def run_function(runtime: Runtime, function: Function, args: list[Value], kwargs: dict[str, Value]) -> Value:
    """Call a function, or say why its answer is missing."""
    missing = _missing_argument(runtime, function, args, kwargs)
    if missing is not None:
        return missing
    return _run(runtime, function, args, kwargs)


def run_method(runtime: Runtime, method: Function, value: Value, args: list[Value], kwargs: dict[str, Value]) -> Value:
    """Call a method. A change whose details are missing makes the changed value missing.

    ``pop`` of a missing position does the same, although the rest of the list would still be known: too careful, never
    wrong.
    """
    missing = _missing_argument(runtime, method, [value, *args], kwargs)
    result = missing if missing is not None else _run(runtime, method, [value, *args], kwargs)
    if type(result) is Missing and method.changes and not (missing is None and method.gives_entry):
        forget(value, result, inside=False, meter=runtime.meter)
    return result


def _missing_argument(
    runtime: Runtime, function: Function, args: list[Value], kwargs: dict[str, Value]
) -> Missing | None:
    missing = missing_in(value for place, value in (*enumerate(args), *kwargs.items()) if place not in function.stores)
    if missing is None and function.looks_inside:
        missing = missing_in(filter(None, (runtime.meter.walk(value) for value in (*args, *kwargs.values()))))
    return missing


def _run(runtime: Runtime, function: Function, args: list[Value], kwargs: dict[str, Value]) -> Value:
    runtime.meter.charge()
    return runtime.meter.made(function.run(runtime, *args, **kwargs))


def items_of(runtime: Runtime, value: Value) -> list[Value]:
    """What a loop over ``value`` goes through."""
    if not isinstance(value, str | ScriptList | ScriptDict | ScriptSet | tuple | range):
        raise TypeError("cannot go through this kind of value")
    runtime.meter.entries(len(value))
    runtime.meter.charge(len(value) // ENTRIES_PER_OPERATION)
    return list(value)


# ------------------------------------------------------------------ functions


def _length(_runtime: Runtime, value: Value, /) -> Value:
    return len(value)


def _keys_for(runtime: Runtime, items: list[Value], key: Value) -> list[Value] | Missing:
    """The values to order by; each one is checked before Python compares them."""
    keys = items if key is None else [runtime.call(key, [item]) for item in items]
    missing = missing_in(filter(None, (runtime.meter.walk(value) for value in keys)))
    if missing is not None:
        return missing
    # Ordering compares every key about log2(n) times.
    runtime.meter.charge(len(keys) * len(keys).bit_length())
    return keys


def _ordered(runtime: Runtime, items: list[Value], key: Value, reverse: Value) -> ScriptList | Missing:
    keys = _keys_for(runtime, items, key)
    if isinstance(keys, Missing):
        return keys
    order = sorted(range(len(items)), key=keys.__getitem__, reverse=bool(reverse))
    return ScriptList(items[position] for position in order)


def _sorted(runtime: Runtime, value: Value, /, *, key: Value = None, reverse: Value = False) -> Value:
    return _ordered(runtime, items_of(runtime, value), key, reverse)


class NoEntriesError(ValueError):
    """``max`` or ``next`` of something that is empty."""


class _NoDefault:
    """Marks a ``default`` that was not given."""


def _extreme(
    choose: Callable[..., int], runtime: Runtime, *values: Value, key: Value = None, default: Value = _NoDefault
) -> Value:
    if len(values) > 1 and default is not _NoDefault:
        raise TypeError("a default goes with one list")
    items = items_of(runtime, values[0]) if len(values) == 1 else list(values)
    if not items:
        if default is _NoDefault:
            raise NoEntriesError("no entries")
        return default
    keys = _keys_for(runtime, items, key)
    return keys if isinstance(keys, Missing) else items[choose(range(len(items)), key=keys.__getitem__)]


def _sum(runtime: Runtime, value: Value, /, start: Value = 0) -> Value:
    items = items_of(runtime, value)
    if type(start) is str:
        raise TypeError("sum() does not join texts: use join")
    if all(isinstance(item, int | float) for item in (start, *items)):
        return sum(items, start)  # Python adds floats more exactly than one by one
    total = start
    for item in items:
        total = calculate(runtime.meter, ast.Add, total, item)
    return total


def _round(_runtime: Runtime, number: Value, ndigits: Value = None) -> Value:
    if not isinstance(number, int | float):
        raise TypeError("not a number")
    if ndigits is not None and abs(ndigits) > MAX_ROUND_DIGITS:
        raise limit_error("round() with too many digits")
    return round(number, ndigits)


def _absolute(_runtime: Runtime, number: Value, /) -> Value:
    return abs(number)


def _integer(runtime: Runtime, value: Value = 0, /, base: Value = None) -> Value:
    if type(value) is str:
        runtime.meter.bits(len(value))  # every digit is at least one bit
        return int(value) if base is None else int(value, base)
    if base is not None or not isinstance(value, int | float):
        raise TypeError("int() takes a number or a text")
    return int(value)


def _float(_runtime: Runtime, value: Value = 0.0, /) -> Value:
    if not isinstance(value, int | float | str):
        raise TypeError("float() takes a number or a text")
    return float(value)


def _text(_runtime: Runtime, value: Value = "", /) -> Value:
    return str(value)


def _boolean(_runtime: Runtime, value: Value = False, /) -> Value:
    return bool(value)


def _any(runtime: Runtime, value: Value, /) -> Value:
    return any(items_of(runtime, value))


def _all(runtime: Runtime, value: Value, /) -> Value:
    return all(items_of(runtime, value))


def _range(runtime: Runtime, *bounds: Value) -> Value:
    numbers = range(*bounds)
    # `len()` itself fails on a range longer than a machine word.
    size = max(0, (numbers.stop - numbers.start + numbers.step - (1 if numbers.step > 0 else -1)) // numbers.step)
    runtime.meter.entries(size)
    return numbers


def _enumerate(runtime: Runtime, value: Value, start: Value = 0) -> Value:
    return ScriptList(enumerate(items_of(runtime, value), start))


def _zip(runtime: Runtime, *values: Value, strict: Value = False) -> Value:
    return ScriptList(zip(*(items_of(runtime, value) for value in values), strict=bool(strict)))


def _reversed(runtime: Runtime, value: Value, /) -> Value:
    if isinstance(value, ScriptSet):
        raise TypeError("a set has no order")
    return ScriptList(reversed(items_of(runtime, value)))


def _list(runtime: Runtime, value: Value = (), /) -> Value:
    return ScriptList(items_of(runtime, value))


def _tuple(runtime: Runtime, value: Value = (), /) -> Value:
    return tuple(items_of(runtime, value))


def _dict(runtime: Runtime, value: Value = (), /, **named: Value) -> Value:
    made = ScriptDict()
    return _dict_update(runtime, made, value, **named) or made


def _set(runtime: Runtime, value: Value = (), /) -> Value:
    return ScriptSet(items_of(runtime, value))


def _map(runtime: Runtime, function: Value, /, *values: Value) -> Value:
    rows = zip(*(items_of(runtime, value) for value in values), strict=False)
    return ScriptList(runtime.call(function, list(row)) for row in rows)


def _filter(runtime: Runtime, function: Value, value: Value, /) -> Value:
    items = items_of(runtime, value)
    answers = items if function is None else [runtime.call(function, [item]) for item in items]
    missing = missing_in(answers)
    return missing or ScriptList(item for item, answer in zip(items, answers, strict=True) if answer)


def _divmod(runtime: Runtime, left: Value, right: Value, /) -> Value:
    return calculate(runtime.meter, ast.FloorDiv, left, right), calculate(runtime.meter, ast.Mod, left, right)


def _isinstance(_runtime: Runtime, value: Value, kinds: Value, /) -> Value:
    wanted = kinds if isinstance(kinds, tuple) else (kinds,)
    if not all(isinstance(kind, Function) and kind.types for kind in wanted):
        raise TypeError("isinstance() takes a type")
    return any(isinstance(value, kind.types) for kind in wanted)


def _next(runtime: Runtime, value: Value, default: Value = _NoDefault, /) -> Value:
    items = items_of(runtime, value)
    if items:
        return items[0]
    if default is _NoDefault:
        raise NoEntriesError("no entries")
    return default


def _json_loads(runtime: Runtime, text: Value, /) -> Value:
    if type(text) is not str:
        raise TypeError("json.loads() takes a text")
    try:
        loaded = json.loads(text)
    except RecursionError as err:
        raise script_error("the JSON text is nested too deeply") from err
    return take_in(loaded, runtime.meter, runtime.clock.zone, records=False)


def _json_dumps(
    _runtime: Runtime,
    value: Value,
    /,
    *,
    indent: Value = None,
    sort_keys: Value = False,
    ensure_ascii: Value = True,
    default: Value = None,
) -> Value:
    if indent is not None and (type(indent) is not int or not 0 <= indent <= MAX_JSON_INDENT):
        raise script_error(f"indent has to be a number from 0 to {MAX_JSON_INDENT}")
    if default is not None and not (isinstance(default, Function) and default.name == "str"):
        raise script_error("json.dumps() takes default=str only")
    return json.dumps(
        value,
        indent=indent,
        sort_keys=bool(sort_keys),
        ensure_ascii=bool(ensure_ascii),
        default=None if default is None else str,
    )


def _plain(function: Callable[..., Value]) -> Callable[..., Value]:
    """A function that needs neither limits nor clock."""
    return lambda _runtime, *args, **kwargs: function(*args, **kwargs)


def _numeric(function: Callable[..., Value]) -> Callable[..., Value]:
    """A function of ``math``: numbers in, a number out."""

    def run(_runtime: Runtime, *args: Value, **kwargs: Value) -> Value:
        if not all(isinstance(arg, int | float) for arg in (*args, *kwargs.values())):
            raise TypeError("not a number")
        return function(*args, **kwargs)

    return run


def _metered(function: Callable[..., Value]) -> Callable[..., Value]:
    return lambda runtime, *args, **kwargs: function(runtime.meter, *args, **kwargs)


def _timed(function: Callable[..., Value]) -> Callable[..., Value]:
    return lambda runtime, *args, **kwargs: function(runtime.clock, *args, **kwargs)


def _clock_read(function: Callable[..., Value]) -> Callable[..., Value]:
    """A function whose value is the time of the run. Before that is known it has none, like a call that did not run."""

    def run(runtime: Runtime, *args: Value, **kwargs: Value) -> Value:
        value = function(runtime.clock, *args, **kwargs)
        return value if runtime.clock.known else Missing(reason=MissingReason.PENDING, source=CallKey(site="clock"))

    return run


def _strptime(runtime: Runtime, text: Value, pattern: Value, /) -> Value:
    return dates.parse_datetime(runtime.clock, runtime.meter.limits, text, pattern)


def _strftime(runtime: Runtime, value: Value, pattern: Value, /) -> Value:
    return value.strftime(dates.checked_date_format(pattern, runtime.meter.limits))


# ------------------------------------------------------------------ methods


def _native(name: str) -> Callable[..., Value]:
    """A method of ``str`` whose result is not much larger than the text."""
    method = getattr(str, name)

    def run(runtime: Runtime, text: str, *args: Value, **kwargs: Value) -> Value:
        runtime.meter.made(text)
        result = method(text, *args, **kwargs)
        return ScriptList(result) if type(result) is list else result

    return run


def _padded(name: str) -> Callable[..., Value]:
    method = getattr(str, name)

    def run(runtime: Runtime, text: str, width: Value, *fill: Value) -> Value:
        runtime.meter.chars(width)
        return method(text, width, *fill)

    return run


def _join(runtime: Runtime, separator: str, parts: Value, /) -> Value:
    items = items_of(runtime, parts)
    if not all(type(item) is str for item in items):
        raise TypeError("join() takes texts only")
    runtime.meter.chars(sum(map(len, items)) + len(separator) * max(0, len(items) - 1))
    return separator.join(items)


def _replace(runtime: Runtime, text: str, old: Value, new: Value, count: Value = -1, /) -> Value:
    found = text.count(old)
    replaced = found if count < 0 else min(found, count)
    runtime.meter.chars(len(text) + replaced * (len(new) - len(old)))
    return text.replace(old, new, count)


def _append(runtime: Runtime, items: ScriptList, item: Value, /) -> None:
    add_in_place(runtime.meter, items, [item])


def _extend(runtime: Runtime, items: ScriptList, more: Value, /) -> None:
    add_in_place(runtime.meter, items, items_of(runtime, more))


def _insert(runtime: Runtime, items: ScriptList, position: Value, item: Value, /) -> None:
    runtime.meter.entries(len(items) + 1)
    items.insert(position, item)


def _sort(runtime: Runtime, items: ScriptList, /, *, key: Value = None, reverse: Value = False) -> Value:
    ordered = _ordered(runtime, list(items), key, reverse)
    if isinstance(ordered, Missing):
        return ordered
    items[:] = ordered
    return None


def _copy_list(_runtime: Runtime, items: ScriptList, /) -> Value:
    return ScriptList(items)


def _dict_update(runtime: Runtime, target: ScriptDict, value: Value = (), /, **named: Value) -> Missing | None:
    if isinstance(value, ScriptDict):
        pairs = list(value.items())
    else:
        pairs = [(key, item) for key, item in (items_of(runtime, pair) for pair in items_of(runtime, value))]
    missing = missing_in(filter(None, (runtime.meter.walk(key) for key, _item in pairs)))
    if missing is not None:
        return missing
    runtime.meter.entries(len(target) + len(pairs) + len(named))
    target.update(pairs)
    target.update(named)
    return None


def _keyed(method: Callable[..., Value]) -> Callable[..., Value]:
    """A dict method that takes a key. A missing part of the key makes the answer missing."""

    def run(runtime: Runtime, target: ScriptDict, key: Value, *default: Value) -> Value:
        runtime.meter.entries(len(target) + 1)
        missing = runtime.meter.walk(key)
        if missing is not None:
            forget(target, missing, inside=False, meter=runtime.meter)
            return missing
        return method(target, key, *default)

    return run


def _dict_copy(_runtime: Runtime, value: ScriptDict, /) -> Value:
    return type(value)(value)


def _set_add(runtime: Runtime, target: ScriptSet, item: Value, /) -> None:
    runtime.meter.entries(len(target) + 1)
    target.items[item] = None


def _set_discard(_runtime: Runtime, target: ScriptSet, item: Value, /) -> None:
    target.items.pop(item, None)


def _set_remove(_runtime: Runtime, target: ScriptSet, item: Value, /) -> None:
    del target.items[item]


def _set_update(runtime: Runtime, target: ScriptSet, *more: Value) -> None:
    for value in more:
        items = items_of(runtime, value)
        runtime.meter.entries(len(target) + len(items))
        target.items.update(dict.fromkeys(items))


def _set_method(kind: type[ast.operator]) -> Callable[..., Value]:
    def run(runtime: Runtime, value: ScriptSet, *others: Value) -> Value:
        result = ScriptSet(value)
        for other in others:
            result = calculate(runtime.meter, kind, result, ScriptSet(items_of(runtime, other)))
        return result

    return run


def _table(*functions: Function) -> dict[str, Function]:
    return {function.name: function for function in functions}


_TEXT_METHODS = (
    "split rsplit splitlines strip lstrip rstrip lower upper title capitalize casefold startswith endswith removeprefix "
    "removesuffix find rfind index count partition rpartition isdigit isalpha isalnum isspace islower isupper"
)
_DICT_METHODS = _table(
    Function("get", _keyed(ScriptDict.get), looks_inside=False, stores=frozenset({2})),
    Function("keys", lambda _runtime, value: ScriptList(value), looks_inside=False),
    Function("values", lambda _runtime, value: ScriptList(value.values()), looks_inside=False),
    Function("items", lambda _runtime, value: ScriptList(value.items()), looks_inside=False),
    Function("pop", _keyed(ScriptDict.pop), looks_inside=False, changes=True, gives_entry=True),
    Function(
        "setdefault",
        _keyed(ScriptDict.setdefault),
        looks_inside=False,
        changes=True,
        gives_entry=True,
        stores=frozenset({2}),
    ),
    Function("update", _dict_update, looks_inside=False, changes=True),
    Function("copy", _dict_copy, looks_inside=False),
    Function("clear", _plain(ScriptDict.clear), looks_inside=False, changes=True),
)
_DATE_METHODS = _table(
    Function("strftime", _strftime),
    Function("isoformat", _plain(date.isoformat)),
    Function("replace", _plain(date.replace)),
    Function("weekday", _plain(date.weekday)),
)

#: Methods per exact type. A type that is not here has none.
METHODS: dict[type, dict[str, Function]] = {
    str: _table(
        *(Function(name, _native(name)) for name in _TEXT_METHODS.split()),
        *(Function(name, _padded(name)) for name in ("zfill", "ljust", "rjust", "center")),
        Function("join", _join),
        Function("replace", _replace),
    ),
    ScriptList: _table(
        Function("append", _append, looks_inside=False, changes=True, stores=frozenset({1})),
        Function("extend", _extend, looks_inside=False, changes=True),
        Function("insert", _insert, looks_inside=False, changes=True, stores=frozenset({2})),
        Function("pop", _plain(ScriptList.pop), looks_inside=False, changes=True, gives_entry=True),
        Function("remove", _plain(ScriptList.remove), changes=True),
        Function("index", _plain(ScriptList.index)),
        Function("count", _plain(ScriptList.count)),
        Function("sort", _sort, changes=True),
        Function("reverse", _plain(ScriptList.reverse), looks_inside=False, changes=True),
        Function("copy", _copy_list, looks_inside=False),
        Function("clear", _plain(ScriptList.clear), looks_inside=False, changes=True),
    ),
    tuple: _table(Function("index", _plain(tuple.index)), Function("count", _plain(tuple.count))),
    ScriptDict: _DICT_METHODS,
    Record: _DICT_METHODS,
    ScriptSet: _table(
        Function("add", _set_add, changes=True),
        Function("discard", _set_discard, changes=True),
        Function("remove", _set_remove, changes=True),
        Function("update", _set_update, changes=True),
        Function("union", _set_method(ast.BitOr)),
        Function("intersection", _set_method(ast.BitAnd)),
        Function("difference", _set_method(ast.Sub)),
    ),
    datetime: _DATE_METHODS
    | _table(
        Function("isoformat", _plain(datetime.isoformat)),
        Function("replace", _timed(dates.replace_in_datetime)),
        Function("date", _plain(datetime.date)),
        Function("time", _plain(datetime.time)),
        Function("astimezone", _timed(dates.to_zone)),
    ),
    date: _DATE_METHODS,
    time: _table(Function("strftime", _strftime), Function("isoformat", _plain(time.isoformat))),
    timedelta: _table(Function("total_seconds", _plain(timedelta.total_seconds))),
    patterns.ScriptMatch: _table(
        Function("group", _plain(patterns.match_group)),
        Function("groups", _plain(patterns.match_groups)),
        Function("groupdict", _plain(patterns.match_groupdict)),
        Function("start", _plain(patterns.match_start)),
        Function("end", _plain(patterns.match_end)),
        Function("span", _plain(patterns.match_span)),
    ),
}
_DAY_FIELDS = frozenset({"year", "month", "day"})
_CLOCK_FIELDS = frozenset({"hour", "minute", "second", "microsecond", "tzinfo"})
#: Fields per exact type. The fields of a record are its keys.
FIELDS: dict[type, frozenset[str]] = {
    datetime: _DAY_FIELDS | _CLOCK_FIELDS,
    date: _DAY_FIELDS,
    time: _CLOCK_FIELDS,
    timedelta: frozenset({"days", "seconds"}),
}
#: Library functions whose first argument is a function, and the name others take one by.
TAKE_A_FUNCTION = frozenset({"map", "filter"})
KEY_PARAMETER = "key"
#: Names of methods that change the value they are called on (``write`` is that of an open file).
CHANGING_METHODS = frozenset(name for table in METHODS.values() for name, method in table.items() if method.changes) | {
    "write"
}

_MATH_FUNCTIONS = ("floor", "ceil", "sqrt", "log", "log10", "log2", "exp", "fabs", "isclose", "hypot")

#: Every name of Python a script can use, by its full name.
LIBRARY: dict[str, Value] = {
    **_table(
        Function("len", _length, looks_inside=False),
        Function("max", partial(_extreme, max)),
        Function("min", partial(_extreme, min)),
        Function("sum", _sum),
        Function("sorted", _sorted),
        Function("round", _round),
        Function("abs", _absolute),
        Function("int", _integer, types=(int,)),
        Function("float", _float, types=(float,)),
        Function("str", _text, types=(str,)),
        Function("bool", _boolean, looks_inside=False, types=(bool,)),
        Function("any", _any),
        Function("all", _all),
        Function("range", _range),
        Function("enumerate", _enumerate, looks_inside=False),
        Function("zip", _zip, looks_inside=False),
        Function("reversed", _reversed, looks_inside=False),
        Function("list", _list, looks_inside=False, types=(ScriptList,)),
        Function("tuple", _tuple, looks_inside=False, types=(tuple,)),
        Function("dict", _dict, looks_inside=False, types=(ScriptDict,)),
        Function("set", _set, types=(ScriptSet,)),
        Function("map", _map, looks_inside=False),
        Function("filter", _filter, looks_inside=False),
        Function("divmod", _divmod),
        Function("isinstance", _isinstance, looks_inside=False),
        Function("next", _next, looks_inside=False),
        Function("datetime", _timed(dates.make_datetime), types=(datetime,)),
        Function("datetime.now", _clock_read(dates.now)),
        Function("datetime.strptime", _strptime),
        Function("datetime.fromisoformat", _timed(dates.read_datetime)),
        Function("datetime.combine", _timed(dates.combine)),
        Function("datetime.date", _plain(dates.make_date), types=(date,)),
        Function("datetime.date.today", _clock_read(dates.today)),
        Function("datetime.date.fromisoformat", _plain(date.fromisoformat)),
        Function("datetime.time", _plain(dates.make_time), types=(time,)),
        Function("datetime.timedelta", _plain(timedelta), types=(timedelta,)),
        Function("datetime.timezone", _plain(dates.fixed_zone)),
        Function("zoneinfo.ZoneInfo", _plain(dates.named_zone)),
        Function("json.loads", _json_loads),
        Function("json.dumps", _json_dumps),
        Function("re.search", _metered(partial(patterns.search, how="search"))),
        Function("re.match", _metered(partial(patterns.search, how="match"))),
        Function("re.fullmatch", _metered(partial(patterns.search, how="fullmatch"))),
        Function("re.findall", _metered(patterns.find_all)),
        Function("re.finditer", _metered(patterns.find_matches)),
        Function("re.split", _metered(patterns.split)),
        Function("re.sub", _metered(patterns.substitute)),
        *(Function(f"math.{name}", _numeric(getattr(math, name))) for name in _MATH_FUNCTIONS),
        *(Function(f"str.{name}", method.run) for name, method in METHODS[str].items()),
    ),
    "datetime.timezone.utc": UTC,
    "datetime.UTC": UTC,
    "math.pi": math.pi,
    "math.e": math.e,
    **{f"re.{name}": int(getattr(re, name)) for name in ("I", "M", "S", "IGNORECASE", "MULTILINE", "DOTALL")},
}
#: These give another value each time a script runs.
READS_THE_CLOCK = frozenset({"datetime.now", "datetime.date.today"})
#: Other ways to write a name of ``LIBRARY``.
SAME_NAME = {
    "datetime.datetime": "datetime",
    "timedelta": "datetime.timedelta",
    "date": "datetime.date",
    "timezone": "datetime.timezone",
    "ZoneInfo": "zoneinfo.ZoneInfo",
    "pytz.timezone": "zoneinfo.ZoneInfo",
    "pytz.utc": "datetime.UTC",
    "pytz.UTC": "datetime.UTC",
}
#: Names a script may use for its own variables; they then lose their meaning.
FREE_NAMES = frozenset({"date", "timezone", "ZoneInfo", "zoneinfo", "pytz"})

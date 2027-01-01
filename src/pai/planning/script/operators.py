"""Arithmetic, comparison and indexing on script values, checked before a large value is made."""

from __future__ import annotations

import ast
import operator
from collections.abc import Callable
from typing import Any

from pai.planning.script.errors import script_error
from pai.planning.script.patterns import ScriptMatch
from pai.planning.script.values import (
    NUMBERS,
    TIMES,
    Meter,
    Record,
    ScriptDict,
    ScriptList,
    ScriptSet,
    Value,
)

# Any: the functions of `operator` work on every type; the caller has checked the pair.
_Operation = Callable[[Any, Any], Any]

_ARITHMETIC: dict[type[ast.operator], _Operation] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.BitXor: operator.xor,
}
_ORDER: dict[type[ast.cmpop], _Operation] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_SET_OPERATIONS: dict[type[ast.operator], Callable[[ScriptSet, ScriptSet], ScriptSet]] = {
    ast.BitOr: lambda a, b: ScriptSet((*a, *b)),
    ast.BitAnd: lambda a, b: ScriptSet(item for item in a if item in b),
    ast.Sub: lambda a, b: ScriptSet(item for item in a if item not in b),
    ast.BitXor: lambda a, b: ScriptSet((*(i for i in a if i not in b), *(i for i in b if i not in a))),
}
ARITHMETIC_OPERATORS = frozenset(_ARITHMETIC)
COMPARISONS = frozenset((*_ORDER, ast.In, ast.NotIn, ast.Is, ast.IsNot))
UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
    ast.Not: operator.not_,
}
_SEQUENCES = (str, ScriptList, tuple)


def calculate(meter: Meter, kind: type[ast.operator], left: Value, right: Value) -> Value:
    """``left <operator> right``."""
    types = type(left), type(right)
    if types[0] in NUMBERS and types[1] in NUMBERS:
        return _numbers(meter, kind, left, right)
    if types[0] is ScriptSet and types[1] is ScriptSet and kind in _SET_OPERATIONS:
        meter.entries(len(left) + len(right))
        return _SET_OPERATIONS[kind](left, right)
    if kind is ast.Add and types[0] is types[1] and types[0] in _SEQUENCES:
        (meter.chars if types[0] is str else meter.entries)(len(left) + len(right))
        joined = left + right
        return meter.made(ScriptList(joined) if types[0] is ScriptList else joined)
    if kind is ast.Mult and (types[0] in _SEQUENCES or types[1] in _SEQUENCES):
        return _repeated(meter, left, right)
    if kind is ast.Mod and types[0] is str:
        raise script_error("% on a text is not available: use an f-string")
    if kind is ast.BitOr and isinstance(left, ScriptDict) and isinstance(right, ScriptDict):
        meter.entries(len(left) + len(right))
        return (Record if types[0] is Record else ScriptDict)({**left, **right})
    if any(kind_of in TIMES for kind_of in types) and all(kind_of in (*TIMES, *NUMBERS) for kind_of in types):
        return _ARITHMETIC[kind](left, right)
    raise TypeError("these two kinds of value do not go together")


def _numbers(meter: Meter, kind: type[ast.operator], left: Value, right: Value) -> Value:
    if isinstance(left, int) and isinstance(right, int):
        if kind is ast.Mult:
            meter.bits(left.bit_length() + right.bit_length() - 1)
        elif kind is ast.Pow and right > 0 and abs(left) > 1:
            meter.bits((left.bit_length() - 1) * right + 1)  # the smallest size the result can have
    result = _ARITHMETIC[kind](left, right)
    if isinstance(result, complex):
        raise script_error("the result is not a real number")
    return meter.made(result)


def _repeated(meter: Meter, left: Value, right: Value) -> Value:
    sequence, times = (left, right) if type(left) in _SEQUENCES else (right, left)
    if type(times) not in (int, bool):
        raise TypeError("a text or a list can only be repeated a whole number of times")
    (meter.chars if type(sequence) is str else meter.entries)(len(sequence) * max(0, times))
    repeated = sequence * times if len(sequence) else sequence[:]
    return meter.made(ScriptList(repeated) if type(sequence) is ScriptList else repeated)


def add_in_place(meter: Meter, target: ScriptList, items: list[Value]) -> None:
    """``target += items``."""
    meter.entries(len(target) + len(items))
    target.extend(items)


def compare(kind: type[ast.cmpop], left: Value, right: Value) -> bool:
    """``left <comparison> right``. The caller has walked both values."""
    if kind is ast.Is:
        return left is right
    if kind is ast.IsNot:
        return left is not right
    if kind in (ast.In, ast.NotIn):
        if not isinstance(right, str | ScriptList | ScriptDict | ScriptSet | tuple | range):
            raise TypeError("cannot look inside this kind of value")
        return (left in right) is (kind is ast.In)
    return bool(_ORDER[kind](left, right))


def unary(kind: type[ast.unaryop], value: Value) -> Value:
    """``-value``, ``+value`` or ``not value``."""
    if kind is not ast.Not and type(value) not in (*NUMBERS, *TIMES):
        raise TypeError("not a number")
    return UNARY_OPERATORS[kind](value)


def get_item(meter: Meter, container: Value, key: Value) -> Value:
    """``container[key]``, for a slice as well."""
    if not isinstance(container, str | ScriptList | ScriptDict | tuple | range | ScriptMatch):
        raise TypeError("this kind of value has no entries")
    if isinstance(key, slice) and isinstance(container, ScriptDict | ScriptMatch):
        raise TypeError("only a list or a text can be sliced")
    value: Value = container[key]
    if isinstance(key, slice):
        return meter.made(ScriptList(value) if type(container) is ScriptList else value)
    return value


def set_item(meter: Meter, container: Value, key: Value, value: Value) -> None:
    """``container[key] = value``."""
    if isinstance(container, ScriptDict):
        if key not in container:
            meter.entries(len(container) + 1)
    elif not isinstance(container, ScriptList):
        raise TypeError("the entries of this kind of value cannot be changed")
    elif isinstance(key, slice):
        raise TypeError("a slice cannot be assigned")
    container[key] = value

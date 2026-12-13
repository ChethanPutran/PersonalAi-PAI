"""Safe calculator and unit converter (no ``eval``: the expression is parsed and only whitelisted nodes run)."""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from typing import Any

MAX_EXPR_CHARS = 200
_MAX_FACTORIAL_ARG = 2000
_MAX_POWER_EXPONENT = 10_000
_MAX_CALL_ARGS = 8
_PLAIN_INT_LIMIT = 1e15  # a whole-number float below this prints as an int
_MAX_INT_BITS = 20_000  # a result bigger than this is refused (2**999999 must not hang the server)

_BIN: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _factorial(n: Any) -> int:
    if not isinstance(n, int) or isinstance(n, bool) or n < 0 or n > _MAX_FACTORIAL_ARG:
        raise CalcError(f"factorial needs a whole number from 0 to {_MAX_FACTORIAL_ARG}")
    return math.factorial(n)


_UNARY: dict[type, Callable[[Any], Any]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS: dict[str, Callable[..., Any]] = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "floor": math.floor,
    "ceil": math.ceil,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "exp": math.exp,
    "factorial": _factorial,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


class CalcError(ValueError):
    """The expression cannot be evaluated; the message is safe to show the user."""


def _check(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CalcError("only numbers are allowed")
    if isinstance(value, int) and value.bit_length() > _MAX_INT_BITS:
        raise CalcError("that number is too large")
    return value


def _eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        return _check(node.value)
    if isinstance(node, ast.Name):
        if node.id in _CONSTS:
            return _CONSTS[node.id]
        raise CalcError(f"unknown name '{node.id}'")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _check(_UNARY[type(node.op)](_eval(node.operand)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(b) > _MAX_POWER_EXPONENT or (
                isinstance(a, int) and isinstance(b, int) and b > 0 and b * max(1, abs(a)).bit_length() > _MAX_INT_BITS
            ):
                raise CalcError("that power is too large")
        try:
            return _check(_BIN[type(node.op)](a, b))
        except ZeroDivisionError:
            raise CalcError("division by zero") from None
        except OverflowError:
            raise CalcError("that number is too large") from None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        if len(node.args) > _MAX_CALL_ARGS:
            raise CalcError("too many arguments")
        try:
            return _check(_FUNCS[node.func.id](*[_eval(a) for a in node.args]))
        except CalcError:
            raise
        except (ValueError, TypeError, OverflowError, ZeroDivisionError):
            raise CalcError(f"{node.func.id}() cannot take those values") from None
    raise CalcError("only numbers, + - * / // % ** ( ) and a few functions (sqrt, round, sin, log ...) are allowed")


def evaluate(expr: str) -> Any:
    expr = (expr or "").strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not re.search(r"[A-Za-z_]\s*\(", expr):  # "1,000 * 2" is a thousands separator; "max(3,9)" is not
        expr = expr.replace(",", "")
    if not expr:
        raise CalcError("nothing to calculate")
    if len(expr) > MAX_EXPR_CHARS:
        raise CalcError(f"the expression is longer than {MAX_EXPR_CHARS} characters")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise CalcError("that is not a valid expression") from None
    return _eval(tree)


# ------------------------------------------------------------------ units

# unit -> (dimension, factor to the dimension's base unit)
_UNITS: dict[str, tuple[str, float]] = {}


def _add(dim: str, base_factor: dict[str, float], aliases: dict[str, str]) -> None:
    for name, f in base_factor.items():
        _UNITS[name] = (dim, f)
    for alias, name in aliases.items():
        _UNITS[alias] = _UNITS[name]


_add(
    "length",
    {"m": 1, "km": 1000, "cm": 0.01, "mm": 0.001, "mi": 1609.344, "ft": 0.3048, "in": 0.0254, "yd": 0.9144},
    {
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "kilometer": "km",
        "kilometers": "km",
        "kilometre": "km",
        "kilometres": "km",
        "mile": "mi",
        "miles": "mi",
        "foot": "ft",
        "feet": "ft",
        "inch": "in",
        "inches": "in",
        "yard": "yd",
        "yards": "yd",
        "centimeter": "cm",
        "centimeters": "cm",
        "millimeter": "mm",
        "millimeters": "mm",
    },
)
_add(
    "mass",
    {"kg": 1, "g": 0.001, "mg": 1e-6, "lb": 0.45359237, "oz": 0.028349523125, "t": 1000},
    {
        "kilogram": "kg",
        "kilograms": "kg",
        "gram": "g",
        "grams": "g",
        "pound": "lb",
        "pounds": "lb",
        "lbs": "lb",
        "ounce": "oz",
        "ounces": "oz",
        "tonne": "t",
        "tonnes": "t",
    },
)
_add(
    "volume",
    {
        "l": 1,
        "ml": 0.001,
        "gal": 3.785411784,
        "cup": 0.2365882365,
        "floz": 0.0295735295625,
        "tbsp": 0.0147867647813,
        "tsp": 0.00492892159375,
    },
    {
        "liter": "l",
        "liters": "l",
        "litre": "l",
        "litres": "l",
        "milliliter": "ml",
        "milliliters": "ml",
        "gallon": "gal",
        "gallons": "gal",
        "cups": "cup",
    },
)
_add(
    "time",
    {"s": 1, "min": 60, "h": 3600, "d": 86400, "wk": 604800, "ms": 0.001},
    {
        "sec": "s",
        "second": "s",
        "seconds": "s",
        "minute": "min",
        "minutes": "min",
        "mins": "min",
        "hr": "h",
        "hrs": "h",
        "hour": "h",
        "hours": "h",
        "day": "d",
        "days": "d",
        "week": "wk",
        "weeks": "wk",
    },
)
_add(
    "data",
    {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4},
    {"byte": "b", "bytes": "b"},
)
_add(
    "speed",
    {"m/s": 1, "km/h": 1 / 3.6, "mph": 0.44704, "kn": 0.514444},
    {"kmh": "km/h", "kph": "km/h", "knot": "kn", "knots": "kn"},
)
_TEMPS = {"c": "c", "celsius": "c", "°c": "c", "f": "f", "fahrenheit": "f", "°f": "f", "k": "k", "kelvin": "k"}

_CONVERT_RE = re.compile(
    r"^\s*(?P<val>[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*(?P<src>[A-Za-z°/]+)\s+(?:to|in|into)\s+(?P<dst>[A-Za-z°/]+)\s*$",
    re.I,
)


def _to_c(v: float, u: str) -> float:
    return v if u == "c" else (v - 32) * 5 / 9 if u == "f" else v - 273.15


def _from_c(v: float, u: str) -> float:
    return v if u == "c" else v * 9 / 5 + 32 if u == "f" else v + 273.15


def try_convert(expr: str) -> dict[str, Any] | None:
    """``"5 km to miles"`` -> result dict, ``None`` if it is not a conversion. Raises CalcError for a bad one."""
    m = _CONVERT_RE.match(expr or "")
    if not m:
        return None
    val, src, dst = float(m["val"]), m["src"].lower(), m["dst"].lower()
    if src in _TEMPS and dst in _TEMPS:
        out = _from_c(_to_c(val, _TEMPS[src]), _TEMPS[dst])
        return {"expression": f"{m['val']} {m['src']} to {m['dst']}", "result": _fmt(out), "unit": m["dst"]}
    a, b = _UNITS.get(src), _UNITS.get(dst)
    if a is None or b is None:
        raise CalcError(f"I don't know the unit '{m['src'] if a is None else m['dst']}'")
    if a[0] != b[0]:
        raise CalcError(f"cannot convert {a[0]} to {b[0]}")
    return {"expression": f"{m['val']} {m['src']} to {m['dst']}", "result": _fmt(val * a[1] / b[1]), "unit": m["dst"]}


def _fmt(x: Any) -> Any:
    if isinstance(x, float):
        if x != x or x in (math.inf, -math.inf):
            raise CalcError("the result is not a finite number")
        r = float(f"{x:.12g}")
        return int(r) if r.is_integer() and abs(r) < _PLAIN_INT_LIMIT else r
    return x


def calculate(expression: str) -> dict[str, Any]:
    converted = try_convert(expression)
    if converted is not None:
        return converted
    return {"expression": expression.strip(), "result": _fmt(evaluate(expression))}

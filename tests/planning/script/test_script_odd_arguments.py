"""Every function and every method with arguments nobody would give it: an answer or a failure, never an exception."""

from __future__ import annotations

import itertools
import random

import pytest

from pai.planning.script.check import parse_script
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.interpreter import printed
from pai.planning.script.library import LIBRARY, METHODS, Function
from pai.planning.script.models import Printed, ScriptFailure
from pai.planning.script.program import Program
from tests.planning.script.kit import CLOCK, PATIENT, Host, output
from tests.planning.script.test_script_refused import VALUES

ODD = [
    "0",
    "-1",
    "10 ** 600",
    "1.5",
    "float('nan')",
    "float('inf')",
    "''",
    "'a%Y%Y'",
    "'\\ud800\\0'",
    "'(a+)+$'",
    "'2026-01-01'",
    "None",
    "True",
    "[]",
    "[1, 'a', None]",
    "[[1, 2]]",
    "{}",
    "{'a': [1]}",
    "{1}",
    "()",
    "(1, [2])",
    "range(3)",
    "len",
    "str",
    "(lambda: 1)",
    "(lambda v: v)",
    "datetime.now()",
    "date(2026, 1, 1)",
    "timedelta(1)",
    "ZoneInfo('Asia/Tokyo')",
    "re.search('a', 'a')",
    "x",
]
NAMES = ("key", "default", "reverse", "indent", "start", "tz", "hour", "days", "tzinfo", "maxsplit", "count", "flags")
PAIRS = 250
ALLOWED = (ScriptErrorCode.SCRIPT_ERROR, ScriptErrorCode.LIMIT, ScriptErrorCode.UNDECIDED)


def _ways(name: str) -> list[str]:
    rng = random.Random(name)
    pairs = [", ".join(rng.sample(ODD, rng.choice((2, 2, 3)))) for _ in range(PAIRS)]
    named = [f"{rng.choice(ODD)}, {word}={odd}" for word, odd in itertools.product(NAMES, rng.sample(ODD, 6))]
    return ["", *ODD, *pairs, *named, *(f"{word}={rng.choice(ODD)}" for word in NAMES)]


def _check(text: str, host: Host) -> None:
    parsed = parse_script(text, host, PATIENT)
    if not isinstance(parsed, Program):
        return
    answer = printed(parsed, host, CLOCK)
    assert isinstance(answer, Printed) or answer.code in ALLOWED, text
    if isinstance(answer, ScriptFailure):
        assert "2026-01-01" not in answer.text  # the text says what is wrong, not with which value


@pytest.mark.parametrize("name", sorted(name for name, value in LIBRARY.items() if isinstance(value, Function)))
def test_library_functions(name: str) -> None:
    host = Host({"server.open": "text", "server.ls": [{"k": 1}]})
    for arguments in _ways(name):
        _check(f"x = server.cat('p')\ny = {name}({arguments})\nprint(y, [y] == [y], f'{{y}}')", host)


@pytest.mark.parametrize("kind", [kind for kind, (_text, value_type) in VALUES.items() if value_type in METHODS])
def test_methods(kind: str) -> None:
    expression, value_type = VALUES[kind]
    host = Host({"server.open": "text", "server.ls": [{"k": 1}]})
    for name in METHODS[value_type]:
        for arguments in _ways(f"{kind}.{name}"):
            _check(f"x = server.cat('p')\nv = {expression}\ny = v.{name}({arguments})\nprint(y, v)", host)


@pytest.mark.parametrize("operator", ["+", "-", "*", "/", "//", "%", "**", "&", "|", "^", "==", "<", "in", "is", "and"])
def test_operators(operator: str) -> None:
    host = Host()
    for left, right in itertools.product(ODD, ODD):
        _check(f"x = server.cat('p')\na = {left}\nb = {right}\nprint(a {operator} b)", host)
        if operator not in ("==", "<", "in", "is", "and"):
            _check(f"x = server.cat('p')\na = {left}\na {operator}= {right}\nprint(a)", host)


@pytest.mark.parametrize("name", ["datetime", "date", "datetime.time"])
def test_a_date_is_not_made_from_raw_bytes(name: str) -> None:
    """Python takes them, for pickle, and checks neither day nor hour."""
    answer = output(f"print({name}('\\x07\\xea\\x01\\xff'), {name}('\\x07\\xea\\x01' + '\\xff' * 7))")
    assert isinstance(answer, ScriptFailure)
    assert answer.text.startswith("TypeError")


def test_places_in_values() -> None:
    host = Host()
    for value, key in itertools.product(ODD, ODD):
        _check(f"x = server.cat('p')\nv = {value}\nprint(v[{key}], v[{key}:], v[:{key}:{key}])", host)
        _check(f"x = server.cat('p')\nv = {value}\nv[{key}] = 1\nprint(v)", host)
        _check(f"x = server.cat('p')\na, *b = {value}\nfor c in {value}:\n    print(c, f'{{c:{{{key}}}}}')", host)

"""Limits hold before a large value is made, and always end in a failure that says so (PAI-ORCH-043, section 8)."""

from __future__ import annotations

import time
import tracemalloc

import pytest

from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.models import ScriptFailure, ScriptLimits
from tests.planning.script.kit import Host, issues, output, program, said

GROWING = [
    "'a' * 10 ** 10",
    "10 ** 10 * 'a'",
    "[0] * 10 ** 10",
    "(0,) * 10 ** 10",
    "10 ** 10 ** 10",
    "2 ** 100000",
    "(2 ** 2000) * (2 ** 2000)",
    "(-2) ** 99999",
    "f'{1:>999999999}'",
    "f'{1.5:.999999999f}'",
    "f'{1:{10 ** 9}}'",
    "f'{\"a\":0000000000000999999999}'",
    "'a'.ljust(10 ** 9)",
    "'a'.rjust(10 ** 9)",
    "'a'.center(10 ** 9)",
    "'a'.zfill(10 ** 9)",
    "'a'.join(['b' * 200000, 'c' * 200000])",
    "('a' * 1000).join(['b'] * 9999)",
    "('a' * 200000).replace('a', 'bbb')",
    "('a' * 200000).replace('', 'bbb')",
    "re.sub('a', 'b' * 1000, 'a' * 1000)",
    "re.sub('(a+)', r'\\1' * 100, 'a' * 10000)",
    "list(range(10 ** 10))",
    "range(10 ** 10)",
    "[0 for a in range(9999) for b in range(9999)]",
    "'a' * 200000 + 'b' * 200000",
    "[0] * 9000 + [0] * 9000",
    "json.dumps(['a' * 100000] * 9)",
    "json.dumps([[0] * 100] * 9999, indent=8)",
    "str(['a' * 100000] * 9)",
    "json.loads('[' * 5000 + ']' * 5000)",
    "json.loads('[' + '0,' * 20000 + '0]')",
    "round(5, -10 ** 9)",
    "round(2 ** 2000, -10 ** 9)",
    "int('9' * 5000)",
    "int('9' * 250000)",
    "str(10 ** 600 * 10 ** 600)",
    "'a b ' * 50000 == ('a b ' * 50000).split()",
    "math.exp(10)  if 0 else [[0] * 9999] * 9999 == [[0] * 9999] * 9999",
    "sum([[0] * 5000] * 50, [])",
    "('a' * 250000).title().split('A')  and list('a' * 250000)",
]


@pytest.mark.parametrize("expression", GROWING)
def test_a_value_that_gets_too_large_is_refused_before_it_is_made(expression: str) -> None:
    tracemalloc.start()
    try:
        start = time.monotonic()
        answer = output(f"print({expression})", limits=ScriptLimits(max_seconds=30))
        took = time.monotonic() - start
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert isinstance(answer, ScriptFailure), "nothing stopped it"
    assert answer.code in (ScriptErrorCode.LIMIT, ScriptErrorCode.SCRIPT_ERROR)
    assert peak < 60_000_000
    assert took < 10


@pytest.mark.parametrize(
    "text",
    [
        "s = 'ab'\nfor i in range(100):\n    s += s",
        "s = [1]\nfor i in range(100):\n    s += s",
        "s = [1]\nfor i in range(100):\n    s = [s, s]\nprint(s)",
        "s = ()\nfor i in range(100):\n    s = (s, s)\nd = {s: 1}",
        "s = ()\nfor i in range(25):\n    s = (s, s)\nprint({s} == {s})",
        "s = 3\nfor i in range(100):\n    s *= s",
        "s = [1]\nfor v in s:\n    s.append(v)",
        "for a in range(9999):\n    for b in range(9999):\n        pass",
        "s = {}\nfor a in range(99999):\n    s[a] = 1",
        "s = set()\nfor a in range(99):\n    for b in range(999):\n        s.add((a, b))",
        "rows = ['a' * 200000 for i in range(9999)]",
        "s = list(range(9999))\nfor i in range(9999):\n    s.sort(key=lambda v: -v)",
        "s = 'a' * 200000\nfor i in range(9999):\n    b = s.upper()",
        "s = 'a' * 200000\nfor i in range(99999):\n    b = 'b' in s",
        "s = list(range(9999))\nfor i in range(9999):\n    b = -1 in s",
        "with server.open('p', 'w') as f:\n    for i in range(9999):\n        f.write('a' * 1000)",
        "for i in range(9999):\n    print('a' * 1000)",
    ],
)
def test_a_loop_that_makes_too_much_is_stopped(text: str) -> None:
    tracemalloc.start()
    try:
        answer = output(f"{text}\nprint('done')", limits=ScriptLimits(max_seconds=60))
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert isinstance(answer, ScriptFailure), "nothing stopped it"
    assert answer.code is ScriptErrorCode.LIMIT
    assert peak < 120_000_000


@pytest.mark.parametrize(
    "use", ["str(a)", "a == [a]", "json.dumps(a)", "f'{a}'", "sorted([a, a])", "a in a", "server.cat(a)", "[a] < [a]"]
)
def test_a_list_that_holds_itself_ends_at_the_depth_limit(use: str) -> None:
    answer = output(f"a = []\na.append(a)\nprint({use})")
    assert isinstance(answer, ScriptFailure)
    assert answer.code is ScriptErrorCode.LIMIT


def test_time_is_limited() -> None:
    text = "for a in range(9999):\n    for b in range(9999):\n        pass\nprint('done')"
    start = time.monotonic()
    answer = output(text, limits=ScriptLimits(max_operations=10**8, max_seconds=0.1))
    assert isinstance(answer, ScriptFailure)
    assert answer.code is ScriptErrorCode.LIMIT
    assert time.monotonic() - start < 2


@pytest.mark.parametrize(
    "expression",
    [
        "re.search('(a+)+$', 'a' * 5000 + 'b')",
        "re.findall('(a|a)*b', 'a' * 5000)",
        "re.sub('(x+x+)+y', '', 'x' * 5000)",
        "re.split('(a|aa)+$', 'a' * 5000 + 'b')",
        "re.search('(?:(?:a{65535}){65535}){65535}', 'a')",
        "re.search('((a{1,9999}){1,9999}){1,9999}', 'a')",
        "re.search('a' * 501, 'a')",
    ],
)
def test_a_slow_or_large_pattern_is_stopped(expression: str) -> None:
    start = time.monotonic()
    answer = output(f"print({expression} or '')", limits=ScriptLimits(max_seconds=30))
    assert time.monotonic() - start < 5
    if isinstance(answer, ScriptFailure):
        assert answer.code in (ScriptErrorCode.LIMIT, ScriptErrorCode.SCRIPT_ERROR)


@pytest.mark.parametrize(
    "text",
    [
        "(" * 11000 + ")" * 11000,
        "a = " + "[" * 90 + "]" * 90,
        "a = " + "-" * 11000 + "1",
        "a = " + "+".join(["1"] * 3000),
        "a = " + "not " * 2000 + "1",
        "a = 1" + ".a" * 3000,
        "a = b" + "(1)" * 3000,
        "".join("  " * depth + "if 1:\n" for depth in range(90)) + "  " * 90 + "pass",
        "a = 1\0",
        "a = '\ud800'",
        "a = " + "9" * 5000,
        "a = 0x" + "f" * 5000,
        "a" * 12001,
        "a = 1\n" * 1500,
        "if 1:\n\tpass\n    pass",
        "a = f'{" + "f'{" * 30 + "1" + "}'" * 30 + "}'",
        "",
        "   \n# only a comment\n",
        "pass",
    ],
)
def test_text_that_is_too_much_for_the_parser_is_refused(text: str) -> None:
    for issue in issues(text):
        assert issue.code in (
            ScriptErrorCode.SYNTAX,
            ScriptErrorCode.TOO_LONG,
            ScriptErrorCode.EMPTY,
            ScriptErrorCode.LIMIT,
            ScriptErrorCode.NOT_ALLOWED,
        )


def test_a_plain_sentence_is_the_answer_itself() -> None:
    sentence = "The capital of France is Paris. If you meant another country, say so."
    assert said(sentence) == f"{sentence}\n"


@pytest.mark.parametrize("text", ["a = 1 1", "if a\n    b", "print 'a'", "server.rm('p'", "def f", "for a in b"])
def test_broken_code_is_never_shown_as_an_answer(text: str) -> None:
    assert issues(text)[0].code is ScriptErrorCode.SYNTAX


def test_more_than_forty_calls_are_refused_and_forty_are_not() -> None:
    assert program("server.cat('p')\n" * 40)
    assert issues("server.cat('p')\n" * 41)
    twice = "def f():\n" + "    server.cat('p')\n" * 21 + "f()\nf()"
    assert issues(twice)


def test_functions_that_call_each_other_a_thousand_ways_are_refused_quickly() -> None:
    text = "def f0():\n    print('a')\n" + "".join(
        f"def f{n}():\n    f{n - 1}()\n    f{n - 1}()\n" for n in range(1, 60)
    )
    start = time.monotonic()
    assert issues(f"{text}f59()")
    assert time.monotonic() - start < 2


def test_functions_are_called_twenty_deep_at_most() -> None:
    def chain(depth: int) -> str:
        functions = "".join(f"f{n} = lambda: f{n - 1}()\n" for n in range(1, depth))
        return f"f0 = lambda: 1\n{functions}print(f{depth - 1}())"

    assert said(chain(20)) == "1\n"
    answer = output(chain(21))
    assert isinstance(answer, ScriptFailure)
    assert answer.code is ScriptErrorCode.LIMIT


def test_a_large_result_is_refused_and_not_cut() -> None:
    for result in ("a" * 300_000, [0] * 20_000, 2**5000):
        answer = output("print(server.cat('p'))", Host({"server.cat": result}))
        assert isinstance(answer, ScriptFailure)
        assert answer.code is ScriptErrorCode.LIMIT

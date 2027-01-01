"""What a script cannot do: every refused construct says what to write instead, and no known way out works."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from pai.planning.script.check import parse_script
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.interpreter import _EXPRESSIONS, _STATEMENTS, printed
from pai.planning.script.language import ALLOWED_NODES, METHOD_HINTS, NAME_HINTS, REFUSED_NODES, RESERVED_NAMES
from pai.planning.script.library import FIELDS, METHODS
from pai.planning.script.models import ScriptFailure
from pai.planning.script.patterns import ScriptMatch
from pai.planning.script.program import Program
from pai.planning.script.values import OpenFile, Record, ScriptDict, ScriptList, ScriptSet
from tests.planning.script.kit import CLOCK, PATIENT, Host, issues, output, said

CONSTRUCTS: dict[type[ast.AST], str] = {
    ast.While: "while True:\n    pass",
    ast.ClassDef: "class A:\n    pass",
    ast.Global: "def f():\n    global a\nf()",
    ast.Nonlocal: "def g():\n    a = 1\n    def f():\n        nonlocal a\n    f()\ng()",
    ast.Delete: "a = 1\ndel a",
    ast.Raise: "raise ValueError('a')",
    ast.Assert: "assert 1",
    ast.Match: "match 1:\n    case 1:\n        pass",
    ast.AsyncFunctionDef: "async def f():\n    pass",
    ast.AsyncFor: "async def f():\n    async for a in b:\n        pass",
    ast.AsyncWith: "async def f():\n    async with b:\n        pass",
    ast.Await: "async def f():\n    await b",
    ast.Yield: "def f():\n    yield 1",
    ast.YieldFrom: "def f():\n    yield from [1]",
    ast.NamedExpr: "if (a := 1):\n    pass",
    ast.TryStar: "try:\n    pass\nexcept* ToolError:\n    pass",
    ast.LShift: "a = 1 << 2",
    ast.RShift: "a = 1 >> 2",
    ast.Invert: "a = ~1",
    ast.MatMult: "a = 1 @ 2",
}


def test_every_refused_construct_has_an_example() -> None:
    assert CONSTRUCTS.keys() == REFUSED_NODES.keys()


@pytest.mark.parametrize("kind", CONSTRUCTS)
def test_a_refused_construct_gives_its_hint(kind: type[ast.AST]) -> None:
    word, hint = REFUSED_NODES[kind]
    found = issues(CONSTRUCTS[kind])
    assert any(
        issue.code is ScriptErrorCode.NOT_ALLOWED and word in issue.text and issue.hint == hint for issue in found
    )


def test_every_node_of_python_is_allowed_or_refused_and_every_allowed_one_has_a_handler() -> None:
    assert not ALLOWED_NODES & REFUSED_NODES.keys()
    for base, handlers in ((ast.expr, _EXPRESSIONS), (ast.stmt, _STATEMENTS)):
        allowed = {node for node in ALLOWED_NODES if issubclass(node, base)}
        # These two only stand inside a node that handles them: `a, *b = c` and `a[1:2]`.
        assert allowed - {ast.Starred, ast.Slice} == set(handlers)


@pytest.mark.parametrize("name", sorted(NAME_HINTS))
def test_a_name_models_reach_for_gives_its_hint(name: str) -> None:
    text = f"import {name}" if name in ("sys", "os", "collections", "subprocess", "requests") else f"a = {name}(1)"
    assert NAME_HINTS[name] in [issue.hint for issue in issues(text)]


@pytest.mark.parametrize("name", sorted(METHOD_HINTS))
def test_a_method_models_reach_for_gives_its_hint(name: str) -> None:
    assert METHOD_HINTS[name] in [issue.hint for issue in issues(f"a = 'x'\nb = a.{name}(1)")]


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("a = server.open('p')\nb = a.read()", "with server.open(path) as f:, or server.open(path).read()"),
        ("a = server.open('p', 'w')\na.write('x')", 'with server.open(path, "w") as f:, or server.open(path, "w").write(text)'),
        ("a = server.open('p', 'a')\na.write('x')", 'with server.open(path, "a") as f:, or server.open(path, "a").write(text)'),
    ],
)
def test_a_file_kept_in_a_name_is_told_the_form_it_needs(text: str, form: str) -> None:
    assert form in [issue.hint for issue in issues(text)]


def test_a_parameter_of_another_tool_names_that_tool() -> None:
    assert any("cat(path, tail=5)" in issue.hint for issue in issues("server.grep_count('x', '/a', tail=5)"))


ESCAPES = [
    "a = ().__class__",
    "a = ().__class__.__mro__[1].__subclasses__()",
    "a = ''.__class__",
    "def f():\n    pass\na = f.__globals__",
    "a = (lambda: 1).__code__",
    "a = '{0.__class__}'.format(1)",
    "a = '{x}'.format_map({})",
    "a = f'{().__class__}'",
    "a = [].append.__self__",
    "a = json.__builtins__",
    "a = json.decoder",
    "a = json.loads.__globals__",
    "a = re.sys",
    "a = datetime.sys",
    "a = math.__loader__",
    "a = __import__('os')",
    "a = __builtins__",
    "a = __name__",
    "a = globals()",
    "a = locals()",
    "a = vars()",
    "a = dir()",
    "a = object()",
    "a = super()",
    "a = help()",
    "a = breakpoint()",
    "a = memoryview(b'a')",
    "a = bytes(5)",
    "a = id(1)",
    "a = hash('a')",
    "a = classmethod(1)",
    "a = eval('1')",
    "exec('a = 1')",
    "a = compile('1', '', 'eval')",
    "a = getattr('', 'join')",
    "a = open('/etc/passwd')",
    "import os",
    "import os.path",
    "import json.decoder",
    "from os import system",
    "from json import decoder",
    "from json import *",
    "from . import a",
    "from builtins import eval",
    "import importlib",
    "a = server.__class__",
    "a = server.ls.__globals__",
    "a = server.unknown_tool()",
    "a = server.ls\na()",
    "a = print\na('x')",
    "b = [server.rm]",
    "b = sorted(['p'], key=server.rm)",
    "b = list(map(server.rm, ['p']))",
    "b = [1 for v in [1] if server.rm('p')]",
    "f = lambda: server.rm('p')",
    "def f(a=server.rm('p')):\n    pass",
    "def f():\n    server.rm('p')\nb = list(map(f, [1]))",
    "def f():\n    server.rm('p')\ng = f\ng()",
    "def f():\n    f()\nf()",
    "def f():\n    g()\ndef g():\n    f()\nf()",
    "json = 1",
    "def print(a):\n    pass",
    "server = 1",
    "ToolError = 1",
    "a = json\na.loads = 1",
    "a = {}\na.b = 1",
    "json.loads = 1",
    "a = 1j",
    "a = b'x'",
    "a = ...",
    "print('a', file=1)",
    "f(*[1])",
    "def f(*a):\n    pass\nf()",
    "def f(**a):\n    pass\nf()",
    "a = [*[1]]",
    "a = {**{}}",
    "server.ls(**{'path': 'p'})",
    "server.ls(*['p'])",
    "server.ls('p', nonsense=1)",
    "server.ls('a', 'b', 'c', 'd', 'e', 'f')",
    "server.ls('a', path='b')",
    "try:\n    pass\nexcept:\n    pass",
    "try:\n    pass\nexcept Exception:\n    pass",
    "try:\n    pass\nexcept (ToolError, ValueError):\n    pass",
    "@staticmethod\ndef f():\n    pass",
    "@server.ls\ndef f():\n    pass",
    "with json as a:\n    pass",
    "return 1",
    "break",
    "x = _hidden",
    "def _f():\n    pass\na = _f.__call__",
    "def f(a: server.rm('p')):\n    pass",
    "def f() -> server.rm('p'):\n    pass",
    "a: server.rm('p') = 1",
    "type A = int",
    "def f[T](a):\n    pass",
]


@pytest.mark.parametrize("text", ESCAPES)
def test_known_ways_out_are_refused_before_anything_runs(text: str) -> None:
    found = issues(text)
    assert all(issue.text for issue in found)


VALUES: dict[str, tuple[str, type]] = {
    "text": ("'a'", str),
    "whole number": ("1", int),
    "number": ("1.5", float),
    "bool": ("True", bool),
    "none": ("None", type(None)),
    "list": ("[1]", ScriptList),
    "dict": ("{'k': 1}", ScriptDict),
    "record": ("server.ls('p')[0]", Record),
    "set": ("{1}", ScriptSet),
    "tuple": ("(1, 2)", tuple),
    "range": ("range(3)", range),
    "datetime": ("datetime.now()", datetime),
    "date": ("date(2026, 1, 1)", date),
    "time": ("datetime.now().time()", time),
    "timedelta": ("timedelta(1)", timedelta),
    "match": ("re.search('a', 'a')", ScriptMatch),
    "function": ("(lambda: 1)", type(lambda: 1)),
    "library function": ("len", type(len)),
    "file": ("server.open('p')", OpenFile),
}
PYTHON_TWINS: dict[type, type] = {
    ScriptList: list,
    ScriptDict: dict,
    Record: dict,
    ScriptSet: set,
    ScriptMatch: re.Match,
}


@pytest.mark.parametrize("kind", VALUES)
def test_every_other_attribute_of_every_type_is_refused(kind: str) -> None:
    expression, value_type = VALUES[kind]
    host = Host({"server.ls": [{"k": 1}], "server.open": "text"})
    allowed = METHODS.get(value_type, {}).keys() | set(FIELDS.get(value_type, ()))
    names = set(dir(value_type)) | set(dir(PYTHON_TWINS.get(value_type, value_type)))
    names |= {"__dict__", "__class__", "__globals__", "__code__", "__closure__", "gi_frame", "f_globals", "unknown"}
    assert names - allowed
    for name in sorted(names - allowed):
        for text in (f"v = {expression}\nprint(v.{name})", f"v = {expression}\nprint(v.{name}())"):
            parsed = parse_script(text, host, PATIENT)
            if isinstance(parsed, Program):
                answer = printed(parsed, host, CLOCK)
                assert isinstance(answer, ScriptFailure), (text, answer)
                assert answer.code is ScriptErrorCode.SCRIPT_ERROR


def test_a_field_of_a_result_is_data_and_never_a_method() -> None:
    host = Host({"server.ls": {"items": "data", "keys": [1], "name": "n"}})
    assert said("r = server.ls('p')\nprint(r.items, r.keys, r['name'])", host) == "data [1] n\n"
    assert isinstance(output("r = server.ls('p')\nprint(r.items())", host), ScriptFailure)
    assert said("r = server.ls('p')\nprint(len(r.values()))", host) == "3\n"


def test_names_with_an_underscore_in_front_are_refused_as_fields_of_results_too() -> None:
    assert issues("r = server.ls('p')\nprint(r._secret)")
    assert said("r = server.ls('p')\nprint(r['_plain'])", Host({"server.ls": {"_plain": 1}})) == "1\n"


def test_a_result_that_looks_like_code_stays_text() -> None:
    evil = "__import__('os').system('true')\n{x.__class__}\nserver.rm('/')"
    host = Host({"server.cat": evil})
    text = "t = server.cat('p')\nprint(t)\nprint(f'{t}')\nprint(t.replace('x', t) == t)"
    assert said(text, host).startswith(f"{evil}\n{evil}\n")
    assert [key.site for key in host.asked] == ["c1"]


def test_objects_that_are_not_data_do_not_get_in() -> None:
    answer = output("print(server.cat('p'))", Host({"server.cat": [object()]}))
    assert isinstance(answer, ScriptFailure)
    assert answer.code is ScriptErrorCode.SCRIPT_ERROR


def test_a_script_cannot_change_what_the_host_keeps() -> None:
    kept = {"rows": [1]}
    assert said("r = server.cat('p')\nr['rows'].append(2)\nprint(r['rows'])", Host({"server.cat": kept})) == "[1, 2]\n"
    assert kept == {"rows": [1]}


@pytest.mark.parametrize("name", sorted(RESERVED_NAMES))
def test_a_reserved_name_cannot_be_given_another_value(name: str) -> None:
    for text in (
        f"{name} = 1",
        f"def {name}():\n    pass",
        f"for {name} in [1]:\n    pass",
        f"def f({name}):\n    pass",
    ):
        assert issues(text)


SET_ORDER = """
words = {'pear', 'fig', 'apple', 'plum', 'kiwi', 'date'}
more = words | {'lime', 'lemon'}
for word in more:
    print(word)
print(list(more - {'fig'}), more, [w for w in {w.upper() for w in words}], {w: 1 for w in words})
"""


def test_the_order_of_a_set_is_the_same_in_every_process() -> None:
    code = (
        "from tests.planning.script.kit import said\nfrom tests.planning.script.test_script_refused import SET_ORDER\n"
        "print(said(SET_ORDER))"
    )
    root = Path(__file__).parents[3]
    path = ":".join([str(root), *(entry for entry in sys.path if entry)])
    texts = [
        subprocess.run(
            [sys.executable, "-c", code],
            env={"PYTHONHASHSEED": seed, "PYTHONPATH": path},
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    ]
    assert texts[0] == texts[1]
    assert texts[0].startswith("pear\nfig\napple\n")

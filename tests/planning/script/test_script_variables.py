"""Which assignment a name can come from."""

from __future__ import annotations

import ast

import pytest

from pai.planning.script.variables import Variables

_CASES = [
    # a script, and the numbers that `seen(x)` in it can get
    ("x = 1\nx = 2\nseen(x)", {2}),
    ("x = 1\nif a:\n    x = 2\nseen(x)", {1, 2}),
    ("x = 1\nif a:\n    x = 2\nelse:\n    x = 3\nseen(x)", {2, 3}),
    ("x = 1\nfor i in a:\n    seen(x)\n    x = 2", {1, 2}),
    ("x = 1\nfor i in a:\n    x = 2\n    seen(x)\n    x = 3", {2}),
    ("x = 1\nfor i in a:\n    x = 2\nseen(x)", {1, 2}),
    ("x = 1\nfor i in a:\n    x = 2\nelse:\n    x = 3\nseen(x)", {1, 2, 3}),
    ("x = 1\nfor i in a:\n    if i:\n        x = 2\n        break\n    x = 3\nseen(x)", {1, 2, 3}),
    ("x = 1\ntry:\n    x = 2\n    x = 3\nexcept ToolError:\n    seen(x)", {1, 2, 3}),
    ("x = 1\ntry:\n    x = 2\nexcept ToolError:\n    x = 3\nseen(x)", {2, 3}),
    ("x = 1\ntry:\n    x = 2\nexcept ToolError:\n    x = 3\nfinally:\n    seen(x)", {1, 2, 3}),
    ("x = 1\ndef f():\n    seen(x)\nx = 2\nf()", {1, 2}),
    ("x = 1\ndef f():\n    x = 2\n    return x\nseen(x)", {1}),
    ("x = 1\ng = lambda: seen(x)\nx = 2", {1, 2}),
    ("x = 1\ny = [x for x in a]\nseen(x)", {1}),
    ("x = 1\nx += 2\nseen(x)", {1, 2}),
    ("with a as x:\n    x = 2\nseen(x)", {2}),
]


@pytest.mark.parametrize(("script", "numbers"), _CASES)
def test_where_a_name_can_come_from(script: str, numbers: set[int]) -> None:
    tree = ast.parse(script)
    variables = Variables(tree, {"f"})
    given = {
        variables.of(target): node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AugAssign) and isinstance(node.value, ast.Constant)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    [read] = [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "seen"
    ]
    assert isinstance(read, ast.Name)
    found, todo = set(), [variables.of(read)]
    while todo:
        version = todo.pop()
        if version not in found:
            found.add(version)
            todo += variables.may_be.get(version, ())
    assert {given[version] for version in found if version in given} == numbers

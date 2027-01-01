"""When a step of a script runs, in the words the user reads before its title: ``For each file, only if total > 0: ``.

Taken from the text of the script. What the step really waits for is worked out in ``sites.py``; this is for reading only.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

#: A condition is cut to what the title leaves free, within these bounds.
_MIN_CONDITION = 12
_MAX_CONDITION = 40
_Comprehension = ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp


def when_it_runs(tree: ast.Module, call: ast.Call, *, in_loop: bool, decided: bool, room: int) -> str:
    """The words before the title of a step; empty for a step that runs once, whatever the results are.

    Args:
        tree: The script.
        call: The call of the step in it.
        in_loop: It may run more than once.
        decided: Results decide whether it runs.
        room: The characters that are free before the title. Only the condition is cut to fit.
    """
    targets: list[ast.expr] = []
    conditions: list[tuple[ast.expr, bool]] = []  # the test, and whether it has to hold
    below: ast.AST = call
    for around, inside in _around(tree, call):
        if isinstance(around, ast.For) and inside in around.body:
            targets.append(around.target)
        elif isinstance(around, _Comprehension):
            loops, tests = _rounds(around, inside, below)
            targets += loops
            conditions += [(test, True) for test in tests]
        elif isinstance(around, ast.If) and inside is not around.test:
            conditions.append((around.test, inside in around.body))
        elif isinstance(around, ast.IfExp) and inside is not around.test:
            conditions.append((around.test, inside is around.body))
        below = inside
    words = [f"for each {_name(targets[0])}" if targets else "for each"] if in_loop else []
    if decided and conditions:
        words.append(_condition(*conditions[0], room - sum(map(len, words))))
    text = ", ".join(words)
    return f"{text[0].upper()}{text[1:]}: " if text else ""


def _around(tree: ast.Module, node: ast.AST) -> Iterator[tuple[ast.AST, ast.AST]]:
    """What ``node`` is in, from the inside out, each with the part of it that holds ``node``."""
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    while (parent := parents.get(node)) is not None:
        yield parent, node
        node = parent


def _rounds(around: _Comprehension, inside: ast.AST, below: ast.AST) -> tuple[list[ast.expr], list[ast.expr]]:
    """The loops and the conditions of a comprehension that count for a part of it, the nearest first.

    Args:
        around: The comprehension.
        inside: The part of it that holds the call: what it makes, or one of its ``for``.
        below: The part of ``inside`` that holds the call.
    """
    loops = list(around.generators)
    tests = [test for one in loops for test in one.ifs]
    if isinstance(inside, ast.comprehension):
        before = loops[: loops.index(inside)]
        tests = [test for one in before for test in one.ifs]
        if below is inside.iter:  # asked for before the first round of this `for`
            loops = before
        else:
            loops = [*before, inside]
            tests += inside.ifs[: inside.ifs.index(below)] if below in inside.ifs else []
    return [one.target for one in reversed(loops)], tests[::-1]


def _name(target: ast.expr) -> str:
    """``file``, or ``name and size`` for ``for name, size in ...``."""
    return " and ".join(map(ast.unparse, target.elts)) if isinstance(target, ast.Tuple) else ast.unparse(target)


def _condition(test: ast.expr, holds: bool, room: int) -> str:
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):  # `if not files` reads as "unless files"
        test, holds = test.operand, not holds
    word = "only if" if holds else "unless"
    most = min(_MAX_CONDITION, max(_MIN_CONDITION, room - len(f", {word} : ")))
    text = " ".join(ast.unparse(test).split())
    return f"{word} {text if len(text) <= most else text[: most - 1].rstrip() + '…'}"

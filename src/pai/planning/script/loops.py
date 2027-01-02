"""Whether the calls of a loop that changes something may run one step after the other (PAI-ORCH-045, section 4.3).

A step in a loop makes all its calls before the next step starts: for ``cp(f); rm(f)`` first every copy, then every
delete. Python would take turns. That gives the same result when each round works on something of its own, and another one
in ``if server.df()[0].free_gb < 10: server.rm(f)``, which would look ten times first and then delete everything. Here the
text of the script is looked at; what only the values show is checked while it runs (``ScriptRunner``).
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

_Comprehension = ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp
_Loop = ast.For | _Comprehension


class Loops:
    """The loops of one script."""

    def __init__(self, tree: ast.Module) -> None:
        """``tree`` of the checked script."""
        self._parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        self._of_round: dict[_Loop, frozenset[str]] = {}

    def shared(self, one: ast.Call, other: ast.Call) -> list[_Loop] | None:
        """The loops around both calls, the outermost first.

        ``None`` when that cannot be told: a function is used in places that do not show here."""
        around, around_other = self._around(one), self._around(other)
        if around is None or around_other is None:
            return None
        return [loop for loop in around if loop in around_other]

    def is_written_over(self, call: ast.Call, path: ast.expr) -> bool:
        """Whether a file ``call`` starts anew at ``path`` is the same one in every round of a loop around it.

        Not in a loop that is left with ``break``: that one looks for something and writes it once."""
        return any(
            isinstance(loop, ast.For)
            and not self.differs([path], loop)
            and not any(isinstance(part, ast.Break) for part in ast.walk(loop))
            for loop in self._around(call) or ()
        )

    def differs(self, values: Iterable[ast.expr], loop: _Loop) -> bool:
        """Whether each of ``values`` is made with something that is new in every round of ``loop``."""
        if loop not in self._of_round:
            self._of_round[loop] = _names_of_round(loop)
        return all(_names(value) & self._of_round[loop] for value in values)

    def _around(self, call: ast.Call) -> list[_Loop] | None:
        found: list[_Loop] = []
        node: ast.AST = call
        while (parent := self._parents.get(node)) is not None:
            if isinstance(parent, ast.FunctionDef | ast.Lambda):
                return None
            if isinstance(parent, _Comprehension) or (isinstance(parent, ast.For) and node in parent.body):
                found.append(parent)
            node = parent
        return found[::-1]


def rounds_of(loops: Iterable[_Loop]) -> int:
    """How many numbers of a round belong to ``loops``: a comprehension can have several ``for``."""
    return sum(len(loop.generators) if isinstance(loop, _Comprehension) else 1 for loop in loops)


def _names_of_round(loop: _Loop) -> frozenset[str]:
    """The variable of the loop, and every variable that is made with it inside the loop."""
    targets = [loop.target] if isinstance(loop, ast.For) else [one.target for one in loop.generators]
    names = {name for target in targets for name in _names(target)}
    made = [pair for statement in ast.walk(loop) for pair in _assigned(statement)]
    while new := {name for target, value in made if _names(value) & names for name in _names(target)} - names:
        names |= new
    return frozenset(names)


def _assigned(node: ast.AST) -> list[tuple[ast.AST, ast.AST]]:
    """Every target that ``node`` sets, with what it is made from."""
    match node:
        case ast.Assign():
            return [(target, node.value) for target in node.targets if isinstance(target, ast.Name | ast.Tuple)]
        case ast.AnnAssign(value=ast.expr() as value):
            return [(node.target, value)]
        case ast.For() | ast.comprehension():
            return [(node.target, node.iter)]
        case _:
            return []


def _names(node: ast.AST) -> set[str]:
    return {part.id for part in ast.walk(node) if isinstance(part, ast.Name)}

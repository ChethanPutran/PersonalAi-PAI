"""Takes a function under ``@at`` or ``@every`` out of its script, so that it runs without the rest (PAI-ORCH-045, 5.1).

When its time comes the script around it is long over. So it takes along what it needs: the functions it calls and the
fixed values above it. A value the script got from a call, or changes later, would be another one by then; that is a
mistake the model is told about.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Iterable, Iterator

from pai.planning.script.library import CHANGING_METHODS, READS_THE_CLOCK
from pai.planning.script.program import CALLS, NameKind, Program

#: Where a script reaches outside itself, or speaks.
_OUTSIDE = CALLS | {NameKind.PRINT, NameKind.ASK}
#: A value made by one of these can change after it was made.
_CAN_CHANGE = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp, ast.Call)


class NotAlone(ValueError):
    """The function needs something that is gone when it runs. The text is for the model."""


def stand_alone(program: Program, function: ast.FunctionDef) -> str:
    """The script that does what ``function`` does at its time. Raises ``NotAlone``."""
    return _Taken(program, function).script()


class _Taken:
    """One function and what it takes along."""

    def __init__(self, program: Program, function: ast.FunctionDef) -> None:
        self._program = program
        self._function = function
        self._body = copy.copy(function)
        self._body.decorator_list = []
        self._needed: set[ast.stmt] = set()
        self._above = {node.name: node for node in program.tree.body if isinstance(node, ast.FunctionDef)}
        self._set = list(_set_outside(program.tree.body))

    def script(self) -> str:
        self._take(self._body)
        kept = [
            statement
            for statement in self._program.tree.body
            if statement in self._needed or isinstance(statement, ast.Import | ast.ImportFrom)
        ]
        call = ast.Expr(ast.Call(ast.Name(self._function.name, ast.Load()), [], []))
        module = ast.Module([*kept, self._body, call], type_ignores=[])
        return ast.unparse(ast.fix_missing_locations(module))

    def _take(self, part: ast.AST) -> None:
        """Take along what the names in ``part`` stand for."""
        for name in _free_names(part):
            if name in self._set:
                statement = self._value_of(name)
            elif name in self._above and name != self._function.name:
                statement = self._above[name]
            else:  # Python's own, a device, a tool
                continue
            if statement not in self._needed:
                self._needed.add(statement)
                self._take(statement)

    def _value_of(self, name: str) -> ast.stmt:
        """The line that gives ``name`` a value that is still the same when the function runs."""
        given = [line for line in self._program.tree.body if _gives(line) == name]
        if len(given) != 1 or self._set.count(name) != 1 or name in self._above:
            raise self._mistake(name, "can change")
        for node in ast.walk(given[0]):
            reference = self._program.references.get(node)
            if reference is not None and reference.kind in _OUTSIDE:
                raise self._mistake(name, "comes from a call")
            if reference is not None and reference.name in READS_THE_CLOCK:
                raise self._mistake(name, "comes from the clock")
        if any(isinstance(node, _CAN_CHANGE) for node in ast.walk(given[0])):
            if name in self._used_elsewhere(given[0]):
                raise self._mistake(name, "can change")
            if any(_changes(node, name) for node in ast.walk(self._body)):
                raise NotAlone(f"`{self._function.name}` starts anew each time: nothing it puts in `{name}` is kept")
        return given[0]

    def _used_elsewhere(self, line: ast.stmt) -> set[str]:
        """The names the script uses apart from ``line`` and from functions that run at a time of their own."""
        others = [
            statement
            for statement in self._program.tree.body
            if statement is not line and not (isinstance(statement, ast.FunctionDef) and statement.decorator_list)
        ]
        return {node.id for other in others for node in ast.walk(other) if isinstance(node, ast.Name)}

    def _mistake(self, name: str, why: str) -> NotAlone:
        own = self._function.name
        return NotAlone(
            f"`{own}` runs later, and by then `{name}` is gone: it {why} outside. Get or work it out inside `{own}`, or "
            "write the value itself there"
        )


def _free_names(part: ast.AST) -> list[str]:
    """The names ``part`` uses without giving them a value itself, in the order of the text."""
    nodes = list(ast.walk(part))
    own = {node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    own |= {node.arg for node in nodes if isinstance(node, ast.arg)}
    own |= {node.name for node in nodes if isinstance(node, ast.FunctionDef) and node is not part}
    own |= {node.name for node in nodes if isinstance(node, ast.ExceptHandler) and node.name}
    used = (node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load))
    return [name for name in dict.fromkeys(used) if name not in own]


def _set_outside(body: Iterable[ast.stmt]) -> Iterator[str]:
    """Every name the script gives a value outside its functions, once for each time."""
    todo: list[ast.AST] = [statement for statement in body if not isinstance(statement, ast.FunctionDef)]
    while todo:
        node = todo.pop()
        if isinstance(
            node, ast.FunctionDef | ast.Lambda | ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
        ):
            continue  # names of their own
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            yield node.id
        if isinstance(node, ast.ExceptHandler) and node.name:
            yield node.name
        todo += ast.iter_child_nodes(node)


def _gives(line: ast.stmt) -> str:
    """The name a plain ``name = value`` gives a value."""
    targets = line.targets if isinstance(line, ast.Assign) else [line.target] if isinstance(line, ast.AnnAssign) else []
    return targets[0].id if len(targets) == 1 and isinstance(targets[0], ast.Name) else ""


def _changes(node: ast.AST, name: str) -> bool:
    """``name.append(x)`` or ``name[key] = x``."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        held: ast.AST = node.func.value if node.func.attr in CHANGING_METHODS else node
    elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
        held = node.value
    else:
        return False
    return isinstance(held, ast.Name) and held.id == name

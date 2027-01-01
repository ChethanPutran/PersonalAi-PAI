"""What a part of a script could do if it ran: needed when it is not known whether it will.

The interpreter does not enter a block whose condition is not known. Everything the block could set or change must then
count as not known, and so must the rest of the script when the block could end a loop, a function or the script.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pai.planning.script.language import ASK
from pai.planning.script.library import CHANGING_METHODS, KEY_PARAMETER, TAKE_A_FUNCTION
from pai.planning.script.program import NameKind, Program, is_open, own_nodes


class Exit(StrEnum):
    """Ways a block can end more than itself."""

    BREAK = "break"
    CONTINUE = "continue"
    RETURN = "return"
    ASK = ASK
    RAISE = "raise"  # a tool inside `try` that may fail


#: Exits that go no further than the loop they are in.
LOOP_EXITS = frozenset({Exit.BREAK, Exit.CONTINUE})


@dataclass
class Region:
    """What some nodes could do. Names are as written; the interpreter knows what they hold."""

    assigned: set[str] = field(default_factory=set)
    changed: set[str] = field(default_factory=set)  # the value itself: `items.append(x)`
    changed_inside: set[str] = field(default_factory=set)  # something in it or reached through it: `rows[0].append(x)`
    used: set[str] = field(default_factory=set)
    exits: set[Exit] = field(default_factory=set)
    called: set[str] = field(default_factory=set)  # variables that are called, or given away to be called
    anything: bool = False  # what it changes cannot be told from the names


class Regions:
    """Works out regions of one program and remembers them."""

    def __init__(self, program: Program) -> None:
        self._program = program
        self._known: dict[tuple[ast.AST, ...], Region] = {}

    def of(self, nodes: Sequence[ast.AST]) -> Region:
        """What ``nodes`` could do together."""
        key = tuple(nodes)
        if key not in self._known:
            self._known[key] = self._work_out(nodes)
        return self._known[key]

    def _work_out(self, nodes: Sequence[ast.AST]) -> Region:
        region = Region(exits=self._exits(nodes, in_loop=False))
        sources: dict[str, set[str]] = {}  # name -> names whose value it may hold or hold a part of
        held: dict[str, set[str]] = {}  # name -> names whose value is put into its list or dict
        for node in own_nodes(list(nodes)):
            match node:
                case ast.Name(ctx=ast.Load()):
                    region.used.add(node.id)
                case ast.FunctionDef():
                    region.assigned.add(node.name)
                    region.anything |= not node.decorator_list
                case ast.Lambda():
                    region.anything |= any(_changes(inner) for inner in ast.walk(node.body))
                case ast.ExceptHandler(name=str()):
                    region.assigned.add(str(node.name))
                case ast.Assign():
                    for target in node.targets:
                        self._target(region, sources, held, target, node.value)
                case ast.AnnAssign(value=ast.expr() as value):
                    self._target(region, sources, held, node.target, value)
                case ast.AugAssign():
                    if isinstance(node.target, ast.Name):
                        region.changed.add(node.target.id)  # `+=` on a list changes the list itself
                    else:
                        region.changed_inside |= _names(node.target)  # `rows[0] += [x]` changes the list in `rows`
                    self._target(region, sources, held, node.target, node.value)
                case ast.For():
                    self._target(region, sources, held, node.target, node.iter)
                case ast.comprehension():
                    for name in _names(node.target):
                        sources.setdefault(name, set()).update(_names(node.iter))
                case ast.withitem(optional_vars=ast.expr()):
                    self._target(region, sources, held, node.optional_vars, node.context_expr)
                case ast.Call(func=ast.Attribute(value=changed, attr=method)) if (
                    method in CHANGING_METHODS and not is_open(changed, self._program.references)
                ):  # `server.open(...).write(text)` changes a file and no value of the script
                    self._change(region, held, changed, [*node.args, *node.keywords])
            if isinstance(node, ast.Call):
                self._call(region, node)
        _spread(region, sources, held)
        return region

    def _call(self, region: Region, node: ast.Call) -> None:
        """Note the functions that are values of the script: what they change depends on which ones they are."""
        reference = self._program.references.get(node.func)
        functions = [keyword.value for keyword in node.keywords if keyword.arg == KEY_PARAMETER]
        if reference is None and not isinstance(node.func, ast.Attribute):
            functions.append(node.func)
        elif reference is not None and reference.name in TAKE_A_FUNCTION:
            functions.extend(node.args[:1])
        for function in functions:
            if function in self._program.references or isinstance(function, ast.Lambda | ast.Constant):
                continue  # known, or part of the region
            if isinstance(function, ast.Name):
                region.called.add(function.id)
            else:
                region.anything = True

    def _target(
        self,
        region: Region,
        sources: dict[str, set[str]],
        held: dict[str, set[str]],
        target: ast.expr | None,
        value: ast.AST,
    ) -> None:
        if isinstance(target, ast.Name):
            region.assigned.add(target.id)
            sources.setdefault(target.id, set()).update(_names(value))
        elif isinstance(target, ast.Tuple | ast.List):
            for part in target.elts:
                self._target(region, sources, held, part, value)
        elif isinstance(target, ast.Starred):
            self._target(region, sources, held, target.value, value)
        elif isinstance(target, ast.Subscript):
            self._change(region, held, target.value, [value])

    def _change(
        self, region: Region, held: dict[str, set[str]], changed: ast.expr, added: Iterable[ast.AST]
    ) -> None:
        names = _names(changed)
        if isinstance(changed, ast.Name):
            region.changed.add(changed.id)
        else:
            region.changed_inside |= names
        for name in names:
            for node in added:
                held.setdefault(name, set()).update(_names(node))

    def _exits(self, nodes: Iterable[ast.AST], *, in_loop: bool) -> set[Exit]:
        exits: set[Exit] = set()
        for node in nodes:
            match node:
                case ast.Return():
                    exits |= {Exit.RETURN} | self._exits([node.value] if node.value else [], in_loop=in_loop)
                case ast.Break() if not in_loop:
                    exits.add(Exit.BREAK)
                case ast.Continue() if not in_loop:
                    exits.add(Exit.CONTINUE)
                case ast.For():
                    exits |= self._exits([node.iter], in_loop=in_loop) | self._exits(node.body, in_loop=True)
                    exits |= self._exits(node.orelse, in_loop=in_loop)
                case ast.FunctionDef():
                    exits |= self._exits(node.decorator_list, in_loop=in_loop)
                case _:
                    if self._may_ask(node):
                        exits.add(Exit.ASK)
                    exits |= self._exits(ast.iter_child_nodes(node), in_loop=in_loop)
        return exits

    def _may_ask(self, node: ast.AST) -> bool:
        reference = self._program.references.get(node)
        return (reference is not None and reference.kind is NameKind.ASK) or (
            isinstance(node, ast.Name) and node.id in self._program.asking
        )


def _changes(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CHANGING_METHODS


def _names(node: ast.AST) -> set[str]:
    return {inner.id for inner in ast.walk(node) if isinstance(inner, ast.Name)}


def _spread(region: Region, sources: dict[str, set[str]], held: dict[str, set[str]]) -> None:
    """A change through one name also changes what the name got its value from: ``for row in rows: row["x"] = 1``.

    What was put into a list changes only with a part of the list: ``rows.append(row)`` leaves ``row`` as it is."""
    todo = [source for name in region.changed_inside for source in held.get(name, ())]
    todo += [source for name in region.changed | region.changed_inside for source in sources.get(name, ())]
    while todo:
        name = todo.pop()
        if name not in region.changed_inside:
            region.changed_inside.add(name)
            todo.extend(sources.get(name, set()) | held.get(name, set()))

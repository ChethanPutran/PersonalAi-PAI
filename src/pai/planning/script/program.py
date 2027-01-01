"""A checked script: the syntax tree, what its names stand for, and every place that calls a tool, prints or asks.

Functions are followed into: a call in a function used twice stands for two places. Each place is known by its path, the
numbers of the calls that lead to it, so the interpreter can tell at any point whether a place can still be reached.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from pai.planning.script.errors import ScriptErrorCode, ScriptRunError
from pai.planning.script.language import MORE, OPEN_MODES, READ_MODE, WRITE_METHOD
from pai.planning.script.models import CallSite, ScriptLimits

Path = tuple[int, ...]
FunctionNode = ast.FunctionDef | ast.Lambda

#: Prints and questions in one script, functions followed. Tool calls have a limit of their own.
MAX_OUTPUTS = 400


class NameKind(StrEnum):
    """What a name that is not a variable stands for."""

    TOOL = "tool"
    OPEN = "open"  # <device>.open
    SCHEDULE = "schedule"  # @at, @every
    PRINT = "print"
    ASK = "ask"  # ends the script with a text: `ask` and `more`
    LIBRARY = "library"
    CONSTANT = "constant"


#: Calls that reach outside the interpreter.
EFFECTS = frozenset({NameKind.TOOL, NameKind.OPEN, NameKind.SCHEDULE, NameKind.PRINT, NameKind.ASK})
CALLS = frozenset({NameKind.TOOL, NameKind.OPEN, NameKind.SCHEDULE})


@dataclass(frozen=True, slots=True)
class Reference:
    """What a name or a dotted name in the script stands for."""

    kind: NameKind
    name: str


@dataclass(frozen=True)
class Program:
    """A script that passed the check. Nothing in it changes; any number of replays can share it."""

    text: str
    limits: ScriptLimits
    tree: ast.Module
    references: Mapping[ast.AST, Reference]
    spans: Mapping[ast.AST, tuple[int, int]]  # first number of a node, and the first number after it
    calls: tuple[CallSite, ...]
    sites: Mapping[Path, CallSite]
    outputs: frozenset[Path]  # every print and ask
    asking: frozenset[str] = field(default_factory=frozenset)  # functions that may end the script with `ask`
    first_call: int = 1  # the number of the first call
    given: Mapping[str, str] = field(default_factory=dict)  # calls that are never made -> the earlier result they stand for

    @property
    def wants_more(self) -> bool:
        """Whether it may end with ``more(...)``."""
        return any(reference.name == MORE for reference in self.references.values())


def number_nodes(tree: ast.Module) -> dict[ast.AST, tuple[int, int]]:
    """Number the nodes so that a node contains another exactly when its span does."""
    spans: dict[ast.AST, tuple[int, int]] = {}
    count = 0
    open_nodes: list[tuple[ast.AST, int | None]] = [(tree, None)]
    while open_nodes:
        node, first = open_nodes.pop()
        if first is not None:
            spans[node] = (first, count)
            continue
        open_nodes.append((node, count))
        count += 1
        open_nodes.extend((child, None) for child in reversed(list(ast.iter_child_nodes(node))))
    return spans


def own_nodes(roots: list[ast.AST]) -> Iterator[ast.AST]:
    """Every node that runs with ``roots``: the body of a function inside does not."""
    open_nodes = list(roots)
    while open_nodes:
        node = open_nodes.pop()
        yield node
        if isinstance(node, ast.FunctionDef):
            open_nodes.extend((*node.decorator_list, *node.args.defaults, *filter(None, node.args.kw_defaults)))
        else:
            open_nodes.extend(ast.iter_child_nodes(node))


def open_mode(call: ast.Call) -> str | None:
    """The mode of ``<device>.open(...)`` as the tool gets it, ``None`` when it is not a known constant."""
    named = {keyword.arg: keyword.value for keyword in call.keywords}
    mode = call.args[1] if len(call.args) > 1 else named.get("mode")
    if mode is None:
        return READ_MODE
    return OPEN_MODES.get(mode.value) if isinstance(mode, ast.Constant) and isinstance(mode.value, str) else None


def chained_open(call: ast.Call, references: Mapping[ast.AST, Reference]) -> ast.Call | None:
    """The ``<device>.open(...)`` in ``<device>.open(...).write(text)``."""
    opened = call.func.value if isinstance(call.func, ast.Attribute) else None
    return opened if isinstance(opened, ast.Call) and is_open(opened, references) else None


def is_open(node: ast.AST, references: Mapping[ast.AST, Reference]) -> bool:
    """Whether ``node`` is a call of ``<device>.open``."""
    found = references.get(node.func) if isinstance(node, ast.Call) else None
    return found is not None and found.kind is NameKind.OPEN


class SiteFinder:
    """Lists the places that reach outside, in the order Python would come to them."""

    def __init__(
        self,
        references: Mapping[ast.AST, Reference],
        spans: Mapping[ast.AST, tuple[int, int]],
        functions: Mapping[str, ast.FunctionDef],
        limits: ScriptLimits,
        first_call: int = 1,
    ) -> None:
        """``functions`` are the ones that reach outside, by name."""
        self._references = references
        self._spans = spans
        self._functions = functions
        self._limits = limits
        self._first_call = first_call
        self.calls: dict[Path, CallSite] = {}
        self.outputs: set[Path] = set()

    def visit(self, node: ast.AST, path: Path = ()) -> None:
        """Add the places of ``node``."""
        if isinstance(node, ast.With):
            self._visit_with(node, path)
        elif isinstance(node, ast.Call):
            self._visit_call(node, path)
        else:
            for child in _in_order(node):
                self.visit(child, path)

    def _visit_with(self, node: ast.With, path: Path) -> None:
        written = []
        for item in node.items:
            if is_open(item.context_expr, self._references) and isinstance(item.context_expr, ast.Call):
                self._visit_arguments(item.context_expr, path)
                if open_mode(item.context_expr) == READ_MODE:
                    self._add(item.context_expr, path)
                else:
                    written.append(item.context_expr)
        for child in node.body:
            self.visit(child, path)
        for opened in reversed(written):  # a file is written when it is closed
            self._add(opened, path)

    def _visit_call(self, node: ast.Call, path: Path) -> None:
        opened = chained_open(node, self._references)
        if opened is not None and isinstance(node.func, ast.Attribute) and node.func.attr == WRITE_METHOD:
            self._visit_arguments(opened, path)
            self._visit_arguments(node, path)
            self._add(opened, path)
            return
        self.visit(node.func, path)
        self._visit_arguments(node, path)
        self._add(node, path)
        function = self._functions.get(node.func.id) if isinstance(node.func, ast.Name) else None
        if function is not None:
            inside = (*path, self._spans[node][0])
            if len(inside) > self._limits.max_call_depth:
                raise ScriptRunError(ScriptErrorCode.TOO_LONG, "too many functions inside each other")
            for child in function.body:
                self.visit(child, inside)

    def _visit_arguments(self, node: ast.Call, path: Path) -> None:
        for child in (*node.args, *node.keywords):
            self.visit(child, path)

    def _add(self, node: ast.Call, path: Path) -> None:
        found = self._references.get(node.func)
        if found is None or found.kind not in EFFECTS:
            return
        place = (*path, self._spans[node][0])
        if found.kind in CALLS:
            number = self._first_call + len(self.calls)
            self.calls[place] = CallSite(id=f"c{number}", tool=found.name, line=node.lineno)
        else:
            self.outputs.add(place)
        if len(self.calls) > self._limits.max_call_sites:
            raise ScriptRunError(
                ScriptErrorCode.TOO_LONG, f"more than {self._limits.max_call_sites} tool calls in one script"
            )
        if len(self.outputs) > MAX_OUTPUTS:
            raise ScriptRunError(ScriptErrorCode.TOO_LONG, f"more than {MAX_OUTPUTS} prints in one script")


def _comprehension_order(node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp) -> list[ast.AST]:
    parts: list[ast.AST] = []
    for generator in node.generators:
        parts.extend((generator.iter, generator.target, *generator.ifs))
    return [*parts, *((node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,))]


#: Nodes Python does not work out in the order they are written.
_ORDER: dict[type[ast.AST], Callable[..., list[ast.AST]]] = {
    ast.Assign: lambda node: [node.value, *node.targets],
    ast.AnnAssign: lambda node: [node.value, node.target] if node.value else [],
    ast.For: lambda node: [node.iter, node.target, *node.body, *node.orelse],
    ast.IfExp: lambda node: [node.test, node.body, node.orelse],
    ast.ListComp: _comprehension_order,
    ast.SetComp: _comprehension_order,
    ast.DictComp: _comprehension_order,
    ast.GeneratorExp: _comprehension_order,
    ast.Dict: lambda node: [part for pair in zip(node.keys, node.values, strict=True) for part in pair if part],
    ast.FunctionDef: lambda node: [*node.decorator_list, *node.args.defaults, *filter(None, node.args.kw_defaults)],
    ast.Lambda: lambda node: [*node.args.defaults, *filter(None, node.args.kw_defaults)],
}


def _in_order(node: ast.AST) -> list[ast.AST]:
    order = _ORDER.get(type(node))
    return order(node) if order is not None else list(ast.iter_child_nodes(node))

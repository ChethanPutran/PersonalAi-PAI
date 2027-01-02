"""Reads what a model writes naturally as it is meant, instead of refusing it (ISS-0549).

Three habits of Python cannot be taken word for word here, and each can mean only one thing:

* ``notes = notes.list()``: a variable with the name of the tools. It gets a name of its own.
* ``for note in notes.list():``: the result is an object with the list in its field ``notes``. The field is written out.
* ``laptop.notes.list()``: notes belong to the user and not to a device. The device is left out.

The text of the script is changed before the checks, so every later part (and who reads the trace) sees a plain script. What
could mean something else stays as it is, and the checks tell the model.

No model and no I/O.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from itertools import count

from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import dotted_name
from pai.planning.script.edits import added_behind, replaced
from pai.planning.script.kinds import Kind, KindType
from pai.planning.script.language import RESERVED_NAMES
from pai.planning.script.program import NameKind, Program
from pai.planning.script.reader import Reading, read_script

#: Fields that only say something about the list next to them. A result with any other field is more than its list.
_ABOUT_THE_LIST = frozenset(
    {"count", "note", "online", "provider", "providers_tried", "query", "source", "summary", "total", "truncated"}
)
#: Functions that go through what they get.
_GO_THROUGH = frozenset("all any enumerate filter len list map max min next reversed set sorted sum tuple zip".split())
_METHODS_OF_A_LIST = frozenset({"append", "extend", "index", "reverse", "sort"})
#: Something can stand right behind these without brackets.
_CLOSED = (ast.Name, ast.Call, ast.Attribute, ast.Subscript)
#: A list taken out can show that the next value is one too: ``first = sorted(notes.list())`` and then ``first[0]``.
_MAX_ROUNDS = 3


def with_own_names(text: str, catalogue: ScriptCatalogue) -> str:
    """The script without devices in front of tools that belong to none, and with its own names for its variables."""
    tree = _tree(text)
    if tree is None:
        return text  # the language check says what is wrong
    alone = [
        (node, rest)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and (rest := _without_device(node, catalogue))
    ]
    if alone:
        text = replaced(text, alone)
        tree = _tree(text) or tree
    renamed = [
        (node, own_name)
        for name in sorted(_taken_names(tree, catalogue))
        for own_name in [_own_name(name, tree, catalogue)]
        for node in _uses_as_variable(name, tree, catalogue)
    ]
    return replaced(text, renamed)


def with_lists_taken_out(
    text: str, program: Program, catalogue: ScriptCatalogue, parse: Callable[[str], object]
) -> str:
    """The script with the list of a result written out wherever it uses the result as the list.

    ``parse`` checks the changed script; one that does not pass is not taken."""
    for _ in range(_MAX_ROUNDS):
        reading = read_script(program, catalogue)
        found = {
            node: f".{name}"
            for node in _used_as_list(program)
            if isinstance(node, _CLOSED) and (name := the_list_in(_kind(node, reading)))
        }
        if not found:
            break
        changed = added_behind(text, found.items())
        again = parse(changed)
        if not isinstance(again, Program):
            break
        text, program = changed, again
    return text


def the_list_in(kind: Kind | None) -> str:
    """The field with the list of a result that is nothing but that list, empty for any other value."""
    if kind is None or kind.type is not KindType.RECORD:
        return ""
    lists = [
        name
        for name, part in kind.fields.items()
        if part is not None and part.type is KindType.LIST and name not in _ABOUT_THE_LIST
    ]
    if len(lists) != 1 or not _ABOUT_THE_LIST.issuperset(name for name in kind.fields if name != lists[0]):
        return ""
    return lists[0]


# ------------------------------------------------------------------ names


def _tree(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def _without_device(node: ast.Attribute, catalogue: ScriptCatalogue) -> str:
    """``notes.list`` for ``laptop.notes.list``; empty when the device belongs there, or its name says where to work."""
    name = dotted_name(node) or ""
    root, _, rest = name.partition(".")
    if catalogue.device(root) is None or catalogue.is_tool(name):
        return ""
    found = catalogue.find(rest)
    if found is None or found.device is not None or catalogue.places(rest):
        return ""
    takes_device = found.tool.device_parameter or any(part.is_device for part in found.tool.parameters)
    names_device = any("device" in part.target for part in found.tool.parameters)
    return "" if takes_device or names_device else rest


def _taken_names(tree: ast.Module, catalogue: ScriptCatalogue) -> set[str]:
    """Variables with the name of a tool, or of tools the script also calls."""
    variables = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    called = {
        name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and (name := dotted_name(node)) and catalogue.is_tool(name)
    }
    return {
        name
        for name in variables - RESERVED_NAMES - _other_names(tree)
        if catalogue.device(name) is None and (catalogue.is_tool(name) or name in called)
    }


def _other_names(tree: ast.Module) -> set[str]:
    """Names that are more than a variable: of functions and what they take, of imports, of an error, of a lambda."""
    found: set[str] = set()
    for node in ast.walk(tree):
        match node:
            case ast.FunctionDef(name=name) | ast.arg(arg=name) | ast.ExceptHandler(name=str(name)):
                found.add(name)
            case ast.alias(name=name, asname=other):
                found.add(other or name.split(".")[0])
            case ast.Global(names=names) | ast.Nonlocal(names=names):
                found.update(names)
            case ast.Assign(targets=targets, value=ast.Lambda()):  # calling it is not calling the tool
                found.update(target.id for target in targets if isinstance(target, ast.Name))
    return found


def _own_name(name: str, tree: ast.Module, catalogue: ScriptCatalogue) -> str:
    """``my_notes`` for ``notes``: a name nothing else has."""
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | _other_names(tree)
    for number in count(1):
        own = f"my_{name}" if number == 1 else f"my_{name}_{number}"
        if own not in used and not catalogue.is_tool(own) and not catalogue.is_namespace(own):
            break
    return own


def _uses_as_variable(name: str, tree: ast.Module, catalogue: ScriptCatalogue) -> list[ast.expr]:
    """Where ``name`` is the variable: everywhere but in a call of the tool."""
    of_tools: set[ast.AST] = set()
    for node in ast.walk(tree):
        called = node.func if isinstance(node, ast.Call) else node if isinstance(node, ast.Attribute) else None
        dotted = dotted_name(called) if called is not None else None
        if called is not None and dotted is not None and catalogue.is_tool(dotted):
            of_tools.update(ast.walk(called))
    return [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == name and node not in of_tools]


# ------------------------------------------------------------------ lists


def _kind(node: ast.expr, reading: Reading) -> Kind | None:
    known = reading.values.get(node)
    return known.kind if known is not None else None


def _used_as_list(program: Program) -> Iterator[ast.expr]:
    """Expressions in places where an object makes no sense and a list does."""
    for node in ast.walk(program.tree):
        match node:
            case ast.For(iter=value) | ast.comprehension(iter=value) | ast.Starred(value=value):
                yield value
            case ast.If(test=value) | ast.IfExp(test=value) | ast.UnaryOp(op=ast.Not(), operand=value):
                yield value  # an object is always true; asked is whether there is anything in it
            case ast.BoolOp(values=values):
                yield from values
            case ast.BinOp(op=ast.Add(), left=left, right=right):
                yield from (left, right)
            case ast.Subscript(value=value, slice=part) if not _is_text(part):
                yield value
            case ast.Call(func=function, args=arguments):
                reference = program.references.get(function)
                if reference is not None and reference.kind is NameKind.LIBRARY and reference.name in _GO_THROUGH:
                    yield from arguments
                elif isinstance(function, ast.Attribute) and function.attr in _METHODS_OF_A_LIST:
                    yield function.value
        if isinstance(node, ast.comprehension):
            yield from node.ifs


def _is_text(part: ast.expr) -> bool:
    """Whether what stands in ``[...]`` can be the name of a field."""
    return not isinstance(part, ast.Slice | ast.UnaryOp) and not (
        isinstance(part, ast.Constant) and isinstance(part.value, int)
    )

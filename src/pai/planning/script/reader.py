"""Reads a checked script once, in order, and notes what is known about every value and every tool call.

It runs nothing. What a branch or a loop may have changed is "not known" afterwards, and nothing is refused for something
that is not known. What is found here is a mistake on every way through the script that comes to that line.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace

from pai.planning.script.catalogue import NamedTool, ScriptCatalogue
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.kinds import DATETIME, MADE_TEXT, NUMBER, TEXT, WHOLE, Kind, KindType, merged
from pai.planning.script.language import MORE, READ_MODE, SCHEDULES, WRITE_METHOD
from pai.planning.script.models import ScriptIssue
from pai.planning.script.program import NameKind, Program, chained_open, open_mode
from pai.planning.script.shell_names import CREATE_FILE, READ_FILE, WRITE_FILE


@dataclass(frozen=True, slots=True)
class Known:
    """What is known about a value: its kind, the tool calls it was made from, and a text that is already certain."""

    kind: Kind | None = None
    calls: frozenset[ast.Call] = frozenset()
    text: str | None = None  # of a device: its script name
    begins: str = ""  # how a text begins for certain when its end is not known: a folder with a file from a loop

    @property
    def start(self) -> str:
        """What the text certainly begins with; empty when nothing is known."""
        return self.begins if self.text is None else self.text


UNKNOWN = Known()


@dataclass(frozen=True, slots=True, eq=False)
class UsedCall:
    """One place of the script that calls a tool."""

    node: ast.Call
    name: str  # as the script writes it, with the device
    found: NamedTool
    capability: str
    arguments: dict[str, ast.expr]
    values: dict[str, Known]
    function: str = ""  # the function of the script it stands in
    scheduled: bool = False  # in a function under @at or @every

    @property
    def device(self) -> str:
        """The script name of the device it runs on, empty when it needs none."""
        return self.found.device.name if self.found.device else ""

    def text(self, name: str) -> str | None:
        """The text an argument has for certain, ``None`` when only a run can tell."""
        known = self.values.get(name)
        return known.text if known is not None else None


@dataclass(slots=True)
class Reading:
    """What the reader found out."""

    calls: list[UsedCall] = field(default_factory=list)
    issues: list[ScriptIssue] = field(default_factory=list)
    devices: set[str] = field(default_factory=set)  # every device the script names or uses
    values: dict[ast.expr, Known] = field(default_factory=dict)
    written: dict[ast.Call, frozenset[ast.Call]] = field(default_factory=dict)  # opened file -> calls its text is from
    printed: bool = False
    asked: bool = False
    wants_more: bool = False  # it may end with `more(...)`, so it need not do everything yet

    def issue(self, node: ast.AST, text: str, hint: str = "") -> None:
        """Note a mistake."""
        found = ScriptIssue(code=ScriptErrorCode.WRONG_USE, line=getattr(node, "lineno", 1), text=text, hint=hint)
        if found not in self.issues:
            self.issues.append(found)

    def has_issue_at(self, node: ast.AST) -> bool:
        """Whether something was already said about this line; one mistake is enough to correct it."""
        return any(issue.line == getattr(node, "lineno", 1) for issue in self.issues)


def read_script(program: Program, catalogue: ScriptCatalogue) -> Reading:
    """Read the script."""
    reader = _Reader(program, catalogue)
    reader.block(program.tree.body)
    return reader.reading


_SAME_TEXT = frozenset(
    "strip lstrip rstrip lower upper title capitalize casefold replace removeprefix removesuffix".split()
)
_PARTS_OF_TEXT = frozenset({"split", "rsplit", "splitlines"})
_SAME_LIST = frozenset({"sorted", "reversed", "list", "tuple", "set"})
_ONE_OF = frozenset({"max", "min", "next"})
_RESULT_OF: dict[str, Kind] = {
    "len": WHOLE,
    "int": WHOLE,
    "sum": NUMBER,
    "float": NUMBER,
    "str": MADE_TEXT,
    "json.dumps": MADE_TEXT,
    "datetime": DATETIME,
    "datetime.now": DATETIME,
    "datetime.strptime": DATETIME,
    "datetime.fromisoformat": DATETIME,
    "datetime.combine": DATETIME,
}
_MADE_BY_METHOD: dict[str, Kind] = {"strftime": MADE_TEXT, "isoformat": MADE_TEXT, "join": MADE_TEXT, "count": WHOLE}

_DICT_METHODS = frozenset({"get", "keys", "values", "items", "pop", "setdefault", "update", "copy", "clear"})
_KIND_OF_CONSTANT = {bool: Kind(KindType.TRUTH), int: WHOLE, float: NUMBER}
_FEW_TOOLS = 2
_SHORTEST_NAME = 3
_NO_CONVERSION = -1  # as in `ast.FormattedValue`: neither !r nor !s
#: Tools without a folder in the call whose result is a file on the device they ran on.
_MAKE_FILES = ("camera.", "screen.")
_VALUE_NAMES = {
    KindType.TEXT: "plain text",
    KindType.WHOLE: "a number",
    KindType.NUMBER: "a number",
    KindType.TRUTH: "True or False",
}


class _Reader:
    """Goes through a script. ``_names`` is what is known about the variables at this point."""

    def __init__(self, program: Program, catalogue: ScriptCatalogue) -> None:
        self._program = program
        self._catalogue = catalogue
        self._names: dict[str, Known] = {}
        self._function = ""
        self._scheduled = False
        self._function_calls: dict[str, frozenset[ast.Call]] = {}
        self.reading = Reading()

    # -------------------------------------------------------------- statements

    def block(self, statements: Iterable[ast.stmt]) -> None:
        """Read statements in order."""
        for statement in statements:
            handler = _STATEMENTS.get(type(statement))
            if handler is not None:
                handler(self, statement)
            else:
                for child in ast.iter_child_nodes(statement):
                    if isinstance(child, ast.expr):
                        self.value(child)

    def _branches(self, *branches: Callable[[], None]) -> None:
        """Parts of which one runs. Afterwards only what is the same after all of them is known."""
        before = dict(self._names)
        after = []
        for branch in branches:
            self._names = dict(before)
            branch()
            after.append(self._names)
        self._names = {name: self._either([names.get(name) for names in after]) for name in set().union(*after)}

    @staticmethod
    def _either(values: Sequence[Known | None]) -> Known:
        known = [value or UNKNOWN for value in values]
        kind = known[0].kind
        for value in known[1:]:
            kind = merged(kind, value.kind)
        text = known[0].text if len({value.text for value in known}) == 1 else None
        begins = known[0].start if len({value.start for value in known}) == 1 else ""
        return Known(kind, frozenset().union(*(value.calls for value in known)), text, begins)

    def _if(self, node: ast.If) -> None:
        self.value(node.test)
        self._branches(lambda: self.block(node.body), lambda: self.block(node.orelse))

    def _for(self, node: ast.For) -> None:
        items = self._loop_over(node.iter)

        def body() -> None:
            self._bind(node.target, items)
            self.block(node.body)

        self._branches(body, lambda: None)
        self.block(node.orelse)

    def _try(self, node: ast.Try) -> None:
        def handler(part: ast.ExceptHandler) -> Callable[[], None]:
            def run() -> None:
                if part.name:
                    self._names[part.name] = UNKNOWN
                self.block(part.body)

            return run

        self._branches(lambda: self.block([*node.body, *node.orelse]), *(handler(part) for part in node.handlers))
        self.block(node.finalbody)

    def _with(self, node: ast.With) -> None:
        for item in node.items:
            opened = item.context_expr
            known = self.value(opened)
            if isinstance(item.optional_vars, ast.Name):
                self._names[item.optional_vars.id] = known
        self.block(node.body)

    def _function_def(self, node: ast.FunctionDef) -> None:
        for decorator in node.decorator_list:
            self.value(decorator)
        outside = dict(self._names), self._function, self._scheduled
        first = len(self.reading.calls)
        arguments = node.args
        for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
            self._names[argument.arg] = UNKNOWN
        self._function = node.name
        self._scheduled = self._scheduled or is_scheduled(node)
        self.block(node.body)
        self._function_calls[node.name] = frozenset(call.node for call in self.reading.calls[first:])
        self._names, self._function, self._scheduled = outside

    def _assign(self, node: ast.Assign) -> None:
        known = self.value(node.value)
        for target in node.targets:
            self._bind(target, known)

    def _assign_annotated(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._bind(node.target, self.value(node.value))

    def _assign_more(self, node: ast.AugAssign) -> None:
        added = self.value(node.value)
        old = (
            self.value(node.target)
            if not isinstance(node.target, ast.Name)
            else self._names.get(node.target.id, UNKNOWN)
        )
        self._bind(node.target, Known(merged(old.kind, added.kind), old.calls | added.calls))

    def _bind(self, target: ast.expr, known: Known) -> None:
        if isinstance(target, ast.Name):
            self._names[target.id] = known
        elif isinstance(target, ast.Tuple | ast.List):
            if known.kind is not None and known.kind.type is KindType.RECORD and known.kind.fields:
                self.reading.issue(target, "the result is one object", f"keep it in one variable; {_has(known.kind)}")
            for part in target.elts:
                self._bind(part.value if isinstance(part, ast.Starred) else part, Known(None, known.calls))
        elif isinstance(target, ast.Subscript | ast.Attribute):
            self._add_to(target.value, known)

    def _add_to(self, holder: ast.expr, added: Known) -> None:
        """Something was put into a list or dict: what it holds also comes from there now."""
        if isinstance(holder, ast.Name) and holder.id in self._names:
            old = self._names[holder.id]
            self._names[holder.id] = Known(old.kind if old.kind and old.kind.item else None, old.calls | added.calls)

    # -------------------------------------------------------------- expressions

    def value(self, node: ast.expr) -> Known:
        """What is known about an expression."""
        handler = _EXPRESSIONS.get(type(node))
        known = handler(self, node) if handler is not None else Known(None, self._parts(node))
        self.reading.values[node] = known
        return known

    def _parts(self, node: ast.AST) -> frozenset[ast.Call]:
        """Read everything inside a node. Returns the calls it is made from."""
        calls: frozenset[ast.Call] = frozenset()
        for child in ast.iter_child_nodes(node):
            calls |= self.value(child).calls if isinstance(child, ast.expr) else self._parts(child)
        return calls

    def _constant(self, node: ast.Constant) -> Known:
        if isinstance(node.value, str):
            return Known(MADE_TEXT, text=node.value)
        return Known(_KIND_OF_CONSTANT.get(type(node.value)))

    def _made_text(self, node: ast.JoinedStr) -> Known:
        calls = self._parts(node)
        return Known(MADE_TEXT, calls, *_joined([self._part(part) for part in node.values]))

    def _part(self, part: ast.expr) -> Known:
        """What is known about one piece of an f-string."""
        if isinstance(part, ast.FormattedValue):
            plain = part.format_spec is None and part.conversion == _NO_CONVERSION
            return self.reading.values[part.value] if plain else UNKNOWN
        return self.reading.values[part]

    def _name(self, node: ast.Name) -> Known:
        return self._constant_of(node) or self._names.get(node.id, UNKNOWN)

    def _constant_of(self, node: ast.expr) -> Known | None:
        """A device (`laptop`) or one of its folders (`laptop.downloads`)."""
        reference = self._program.references.get(node)
        if reference is None or reference.kind is not NameKind.CONSTANT:
            return None
        root, _, folder = reference.name.partition(".")
        self.reading.devices.add(str(self._catalogue.constant(root)))
        text = str(self._catalogue.constant(reference.name))
        return Known(MADE_TEXT if folder else Kind(KindType.DEVICE), text=text)

    def _attribute(self, node: ast.Attribute) -> Known:
        constant = self._constant_of(node)
        if constant is not None or node in self._program.references:
            return constant or UNKNOWN
        holder = self.value(node.value)
        return Known(self._field(node, holder.kind, node.attr), holder.calls)

    def _field(self, node: ast.AST, kind: Kind | None, name: str) -> Kind | None:
        """A field of a result. A name it does not have is a mistake the real result would only show later."""
        if kind is None or kind.type is KindType.DATETIME or kind.type is KindType.DEVICE:
            return None
        if kind.type is KindType.LIST:
            self.reading.issue(node, f"this is a list and has no field `{name}`", "take an item first: [0], or a loop")
            return None
        if kind.type is not KindType.RECORD:
            self.reading.issue(node, f"this is {_VALUE_NAMES[kind.type]} and has no field `{name}`", "use it directly")
            return None
        if not kind.fields or name in kind.fields:
            return kind.fields.get(name)
        elsewhere = [
            tool.name
            for tool in self._catalogue.tools.values()
            if tool.name in self._catalogue.shown and _gives(tool.result, name)
        ]
        alike = [field for field in kind.fields if _short_for(name, field)]
        if alike:
            hint = f"use `{alike[0]}`"
        elif 0 < len(elsewhere) <= _FEW_TOOLS:  # a field many tools have says nothing
            hint = f"`{name}` comes from {' and '.join(elsewhere)}"
        else:
            hint = "leave it out, or use one of these"
        self.reading.issue(node, f"there is no field `{name}`; {_has(kind)}", hint)
        return None

    def _subscript(self, node: ast.Subscript) -> Known:
        holder = self.value(node.value)
        calls = holder.calls | self.value(node.slice).calls
        kind = holder.kind
        if kind is None:
            return Known(None, calls)
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            return Known(self._field(node, kind, node.slice.value), calls)
        if isinstance(node.slice, ast.Slice):
            return Known(kind if kind.type is not KindType.RECORD else None, calls)
        if kind.type is KindType.RECORD and kind.fields and isinstance(node.slice, ast.Constant):
            self.reading.issue(node, "this is not a list", _has(kind))
            return Known(None, calls)
        return Known(kind.item if kind.type is KindType.LIST else TEXT if kind.type is KindType.TEXT else None, calls)

    def _compare(self, node: ast.Compare) -> Known:
        return Known(Kind(KindType.TRUTH), self._parts(node))

    def _if_expression(self, node: ast.IfExp) -> Known:
        test, first, second = self.value(node.test), self.value(node.body), self.value(node.orelse)
        none = isinstance(node.orelse, ast.Constant) and node.orelse.value is None
        return Known(first.kind if none else merged(first.kind, second.kind), test.calls | first.calls | second.calls)

    def _either_of(self, node: ast.BoolOp) -> Known:
        return self._either([self.value(part) for part in node.values])

    def _listed(self, node: ast.List | ast.Tuple | ast.Set) -> Known:
        items = [self.value(part) for part in node.elts]
        item = self._either(items) if items else UNKNOWN
        return Known(Kind(KindType.LIST, item=item.kind), item.calls)

    def _calculated(self, node: ast.BinOp) -> Known:
        left, right = self.value(node.left), self.value(node.right)
        text, begins = _joined([left, right]) if isinstance(node.op, ast.Add) else (None, "")
        return Known(merged(left.kind, right.kind), left.calls | right.calls, text, begins)

    def _comprehension(self, node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp) -> Known:
        before = dict(self._names)
        calls: frozenset[ast.Call] = frozenset()
        for generator in node.generators:
            items = self._loop_over(generator.iter)
            self._bind(generator.target, items)
            calls |= items.calls
            for test in generator.ifs:
                calls |= self.value(test).calls
        if isinstance(node, ast.DictComp):
            calls |= self.value(node.key).calls | self.value(node.value).calls
            kind = None
        else:
            item = self.value(node.elt)
            calls |= item.calls
            kind = Kind(KindType.LIST, item=item.kind)
        self._names = before
        return Known(kind, calls)

    def _loop_over(self, node: ast.expr) -> Known:
        """One item of what a loop goes through."""
        items = self.value(node)
        kind = items.kind
        if kind is not None and kind.type is KindType.RECORD:
            lists = [name for name, part in kind.fields.items() if part is not None and part.type is KindType.LIST]
            if lists:
                self.reading.issue(node, "this is one object and not a list", f"loop over its field `{lists[0]}`")
            return Known(None, items.calls)
        return Known(kind.item if kind is not None and kind.type is KindType.LIST else None, items.calls)

    def _lambda(self, node: ast.Lambda, *arguments: Known) -> Known:
        before = dict(self._names)
        for position, argument in enumerate(node.args.args):
            self._names[argument.arg] = arguments[position] if position < len(arguments) else UNKNOWN
        known = self.value(node.body)
        self._names = before
        return known

    # -------------------------------------------------------------- calls

    def _call(self, node: ast.Call) -> Known:
        opened = chained_open(node, self._program.references)
        if opened is not None and isinstance(node.func, ast.Attribute):
            return self._use_file(node, opened, node.func.attr)
        reference = self._program.references.get(node.func)
        if reference is None:
            return self._call_value(node)
        match reference.kind:
            case NameKind.TOOL:
                return self._tool(node, reference.name)
            case NameKind.OPEN:
                return self._open(node, reference.name)
            case NameKind.LIBRARY:
                return self._library(node, reference.name)
            case NameKind.PRINT:
                self.reading.printed = True
            case NameKind.ASK if reference.name == MORE:
                self.reading.wants_more = True
            case NameKind.ASK:
                self.reading.asked = True
        return Known(None, self._arguments(node))

    def _arguments(self, node: ast.Call) -> frozenset[ast.Call]:
        calls: frozenset[ast.Call] = frozenset()
        for part in (*node.args, *(keyword.value for keyword in node.keywords)):
            calls |= self.value(part).calls
        return calls

    def _tool(self, node: ast.Call, name: str, capability: str = "") -> Known:
        found = self._catalogue.find(name)
        if found is None:
            return Known(None, self._arguments(node))
        order = self._catalogue.parameters(name)
        arguments = dict(zip(order, node.args, strict=False))
        arguments |= {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg in order and keyword.arg}
        self._arguments(node)
        call = UsedCall(
            node=node,
            name=name,
            found=found,
            capability=capability or found.tool.capability,
            arguments=arguments,
            values={part: self.reading.values[value] for part, value in arguments.items()},
            function=self._function,
            scheduled=self._scheduled,
        )
        self.reading.calls.append(call)
        if found.device is not None:
            self.reading.devices.add(found.device.name)
        return Known(_result_kind(call), frozenset({node}))

    def _open(self, node: ast.Call, name: str) -> Known:
        found = self._catalogue.find(name)
        mode = open_mode(node)
        written = WRITE_FILE if found is not None and found.device is not None else CREATE_FILE
        known = self._tool(node, name, READ_FILE if mode == READ_MODE else written)
        return Known(None, known.calls)

    def _use_file(self, node: ast.Call, opened: ast.Call, method: str) -> Known:
        known = self.value(opened)
        sources = self._arguments(node)
        calls = known.calls | sources
        if method == WRITE_METHOD:
            self._wrote(known.calls, sources)
            return Known(None, calls)
        text = Kind(KindType.TEXT, first_part_of_file=True)
        return Known(text if method == "read" else Kind(KindType.LIST, item=TEXT), calls)

    def _call_value(self, node: ast.Call) -> Known:
        """A method, or a function of the script."""
        if not isinstance(node.func, ast.Attribute):
            calls = self._arguments(node)
            name = node.func.id if isinstance(node.func, ast.Name) else ""
            return Known(None, calls | self._function_calls.get(name, frozenset()))
        holder, method = self.value(node.func.value), node.func.attr
        item = Known(holder.kind.item if holder.kind else None, holder.calls)
        sources = self._read_arguments(node, item)
        calls = holder.calls | sources
        if method == WRITE_METHOD:
            self._wrote(holder.calls, sources)
        if method in {"append", "extend", "insert", "add", "update", "setdefault"}:
            self._add_to(node.func.value, Known(None, calls))
        return Known(self._method(node, holder.kind, method), calls)

    def _wrote(self, opened: frozenset[ast.Call], sources: frozenset[ast.Call]) -> None:
        for call in opened:
            self.reading.written[call] = self.reading.written.get(call, frozenset()) | sources

    def _method(self, node: ast.Call, kind: Kind | None, method: str) -> Kind | None:
        if kind is not None and kind.type is KindType.RECORD:
            first = node.args[0] if node.args else None
            if method not in _DICT_METHODS:
                self.reading.issue(node, f"there is no method `{method}` here; {_has(kind)}")
            if method == "get" and isinstance(first, ast.Constant) and isinstance(first.value, str):
                return self._field(node, kind, first.value)
            return None
        if kind is not None and kind.type is KindType.TEXT:
            if method in _SAME_TEXT:
                return kind
            if method in _PARTS_OF_TEXT:
                return Kind(KindType.LIST, item=kind)
        if method == "copy":
            return kind
        return _MADE_BY_METHOD.get(method)

    def _read_arguments(self, node: ast.Call, item: Known, done: Sequence[ast.expr] = ()) -> frozenset[ast.Call]:
        """Read arguments that are not ``done``; a function among them gets ``item``."""
        calls: frozenset[ast.Call] = frozenset()
        for part in (*node.args, *(keyword.value for keyword in node.keywords)):
            if part in done:
                continue
            known = self._lambda(part, item) if isinstance(part, ast.Lambda) else self.value(part)
            self.reading.values[part] = known
            calls |= known.calls
        return calls

    def _library(self, node: ast.Call, name: str) -> Known:
        plain = [part for part in node.args if not isinstance(part, ast.Lambda)]
        source = self.value(plain[0]) if plain else UNKNOWN
        kind = source.kind
        item = Known(kind.item if kind is not None and kind.type is KindType.LIST else None, source.calls)
        calls = source.calls | self._read_arguments(node, item, done=plain[:1])
        if name in _SAME_LIST or name == "filter":
            return Known(kind if kind is not None and kind.type is KindType.LIST else None, calls)
        if name in _ONE_OF and len(plain) == 1:
            return Known(item.kind, calls)
        return Known(_RESULT_OF.get(name), calls)


def _joined(parts: Sequence[Known]) -> tuple[str | None, str]:
    """The certain text of pieces put together (``None``: not all of it is known), and how it certainly begins."""
    begins = ""
    for part in parts:
        begins += part.start
        if part.text is None:
            return None, begins
    return begins, begins


def _result_kind(call: UsedCall) -> Kind | None:
    """What a call gives. Files remember their device; a file read with `head` or `tail` is as long as was asked for."""
    kind = call.found.tool.result
    if kind is None:
        return None
    if call.capability == READ_FILE and {"head", "tail"} & call.arguments.keys():
        return replace(kind, first_part_of_file=False)
    is_file = call.found.tool.view.full_path or call.capability.startswith(_MAKE_FILES)
    return kind.on(call.device) if is_file and call.device else kind


def is_scheduled(node: ast.FunctionDef) -> bool:
    """Whether a function runs later: ``@at(...)`` or ``@every(...)`` is above it."""
    return any(
        isinstance(part, ast.Call) and isinstance(part.func, ast.Name) and part.func.id in SCHEDULES
        for part in node.decorator_list
    )


def _has(kind: Kind) -> str:
    return f"it has {', '.join(kind.fields)}"


def _short_for(name: str, field: str) -> bool:
    """``lat`` for ``latitude``, ``lng`` for ``longitude``."""
    letters = iter(field)
    return len(name) >= _SHORTEST_NAME and name[0] == field[0] and all(letter in letters for letter in name)


def _gives(kind: Kind | None, name: str) -> bool:
    """Whether a result has a field, at the top or in its items."""
    if kind is None:
        return False
    return name in kind.fields or _gives(kind.item, name)


_STATEMENTS: dict[type[ast.stmt], Callable[..., None]] = {
    ast.Assign: _Reader._assign,
    ast.AnnAssign: _Reader._assign_annotated,
    ast.AugAssign: _Reader._assign_more,
    ast.If: _Reader._if,
    ast.For: _Reader._for,
    ast.Try: _Reader._try,
    ast.With: _Reader._with,
    ast.FunctionDef: _Reader._function_def,
}
_EXPRESSIONS: dict[type[ast.expr], Callable[..., Known]] = {
    ast.Constant: _Reader._constant,
    ast.JoinedStr: _Reader._made_text,
    ast.Name: _Reader._name,
    ast.Attribute: _Reader._attribute,
    ast.Subscript: _Reader._subscript,
    ast.Compare: _Reader._compare,
    ast.IfExp: _Reader._if_expression,
    ast.BoolOp: _Reader._either_of,
    ast.BinOp: _Reader._calculated,
    ast.List: _Reader._listed,
    ast.Tuple: _Reader._listed,
    ast.Set: _Reader._listed,
    ast.ListComp: _Reader._comprehension,
    ast.SetComp: _Reader._comprehension,
    ast.GeneratorExp: _Reader._comprehension,
    ast.DictComp: _Reader._comprehension,
    ast.Lambda: _Reader._lambda,
    ast.Call: _Reader._call,
}

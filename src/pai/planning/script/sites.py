"""What stands around every tool call of a script, and which earlier calls it depends on (PAI-ORCH-044, section 5.1).

The answer decides the order of the steps and whether a step is marked as touched by untrusted data, so it may be too
careful and never too short. It is worked out from the names alone: the order of the lines does not matter, the same name
in two functions counts as one variable, and a change of a list counts for every name that may mean the same list.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pai.planning.script.language import OPEN_PARAMETERS, READ_MODE, SCHEDULE_PARAMETERS, WRITE_METHOD
from pai.planning.script.library import CHANGING_METHODS
from pai.planning.script.models import CallSite, ToolNames
from pai.planning.script.program import CALLS, NameKind, Program, chained_open, is_open, open_mode

CONTENT = "content"


class Around(StrEnum):
    """What can keep a call from being made exactly once."""

    CONDITION = "condition"
    LOOP = "loop"
    SCHEDULE = "schedule"
    EXIT = "exit"  # behind a line that may end the script, the function or the loop: `if not files: ask(...)`


@dataclass(frozen=True, slots=True)
class SiteUse:
    """One place that calls a tool, and the earlier places that can matter to it."""

    site: CallSite
    node: ast.Call
    around: frozenset[Around]
    reads: Mapping[str, frozenset[str]]  # parameter as the script names it -> ids of the places it can come from
    decided_by: frozenset[str]  # ids of the places that can decide whether it runs
    in_try: bool  # the script says what to do when it fails
    # ``reads`` and ``decided_by`` hold earlier places only, except in a loop: there a call can depend on a later place of the round before.


#: A name of the script, one of the made-up names below, or the tool call a value comes from.
_Source = str | ast.Call
_Sources = frozenset[_Source]

_NOTHING: _Sources = frozenset()
#: Made-up names; a colon keeps them apart from names of the script.
_ANYTHING = ":anything"
_RUNS = "runs:"  # + function: what decides whether its lines run
_LEAVES = "leaves:"  # + function: what decides whether it ends the script

#: These give a value that is new and cannot be changed, so it is no second name for what they were given.
_NEW_VALUES = frozenset({"len", "str", "int", "float", "bool", "abs", "round", "any", "all", "isinstance"})
_NEW_TEXTS = frozenset(
    {"join", "strip", "lstrip", "rstrip", "split", "splitlines", "lower", "upper", "title", "replace", "strftime"}
    | {"startswith", "endswith", "isoformat", "count"}
)
_LEAVING = (ast.Return, ast.Break, ast.Continue)


def site_uses(program: Program, names: ToolNames) -> list[SiteUse]:
    """Every place of ``program`` that calls a tool, in the order the calls are made."""
    walk = _Walk(program, names)
    walk.block(program.tree.body, _NOTHING, frozenset())
    return walk.uses()


@dataclass
class _Call:
    """What was found about one call in the text. A function used twice makes two places of it."""

    given: dict[str, _Sources]
    control: _Sources
    around: frozenset[Around]
    function: str


@dataclass
class _Names:
    """What flows into which name."""

    flows: dict[str, set[_Source]] = field(default_factory=dict)
    changes: dict[str, set[_Source]] = field(default_factory=dict)  # what is put into the list or dict it means
    _same: dict[str, str] = field(default_factory=dict)  # names that may mean one and the same list

    def flow(self, name: str, sources: Iterable[_Source]) -> None:
        """``name`` may get a value that depends on ``sources``."""
        self.flows.setdefault(name, set()).update(sources)

    def change(self, names: Iterable[str], sources: Iterable[_Source]) -> None:
        """What ``names`` mean may be changed by something that depends on ``sources``."""
        sources = set(sources)
        for name in names:
            self.flow(name, ())
            self.changes.setdefault(name, set()).update(sources)

    def join(self, names: Iterable[str]) -> None:
        """These names may mean the same list or dict, or one that is inside the other."""
        roots = {self._root(name) for name in names}
        if roots:
            first = min(roots)
            self._same.update(dict.fromkeys(roots, first))

    def _root(self, name: str) -> str:
        while self._same.get(name, name) != name:
            name = self._same[name]
        return name

    def solve(self, every_call: Iterable[ast.Call]) -> dict[str, frozenset[ast.Call]]:
        """The calls each name can depend on, through any number of steps."""
        changed: dict[str, set[_Source]] = {}
        for name, sources in self.changes.items():
            changed.setdefault(self._root(name), set()).update(sources)
        flows = {name: sources | changed.get(self._root(name), set()) for name, sources in self.flows.items()}
        known = {name: {s for s in sources if isinstance(s, ast.Call)} for name, sources in flows.items()}
        known[_ANYTHING] = set(every_call)
        growing = True
        while growing:
            growing = False
            for name, sources in flows.items():
                before = len(known[name])
                for source in sources:
                    if isinstance(source, str):
                        known[name] |= known.get(source, set())
                growing |= len(known[name]) > before
        return {name: frozenset(calls) for name, calls in known.items()}


class _Walk:
    """Goes through the script once and notes what flows where."""

    def __init__(self, program: Program, names: ToolNames) -> None:
        self._program = program
        self._tools = names
        self._names = _Names()
        self._calls: dict[ast.Call, _Call] = {}
        self._function = ""  # the one whose lines are being read
        self._functions = {node.name: node for node in ast.walk(program.tree) if isinstance(node, ast.FunctionDef)}
        self._used_in: dict[str, set[tuple[frozenset[Around], str]]] = {}  # function -> where it is used

    # -------------------------------------------------------------- the answer

    def uses(self) -> list[SiteUse]:
        """Put together what was found."""
        known = self._names.solve(self._calls)
        nodes = {span[0]: node for node, span in self._program.spans.items()}
        ids: dict[ast.AST, set[str]] = {}
        for path, site in self._program.sites.items():
            ids.setdefault(nodes[path[-1]], set()).add(site.id)

        looping = {call for call, found in self._calls.items() if Around.LOOP in self._around(found)}

        def before(sources: Iterable[_Source], site: CallSite, node: ast.Call) -> frozenset[str]:
            calls: set[ast.Call] = set()
            for source in sources:
                calls |= known.get(source, frozenset()) if isinstance(source, str) else {source}
            return frozenset(
                name
                for call in calls
                for name in ids.get(call, ())
                if _number(name) < _number(site.id) or (node in looping and call in looping)
            )

        handled = self._handled()
        found = []
        for path, site in self._program.sites.items():
            node = nodes[path[-1]]
            call = self._calls[node] if isinstance(node, ast.Call) else None
            if call is None or not isinstance(node, ast.Call):  # pragma: no cover - the program only lists calls
                raise TypeError("a place of the script is not a call")
            found.append(
                SiteUse(
                    site=site,
                    node=node,
                    around=self._around(call),
                    reads={name: before(sources, site, node) for name, sources in call.given.items()},
                    decided_by=before(call.control, site, node),
                    in_try=any(number in numbers for numbers in handled for number in path),
                )
            )
        return sorted(found, key=lambda use: _number(use.site.id))

    def _handled(self) -> list[frozenset[int]]:
        """For every ``try`` with an ``except``, the numbers of the nodes whose failure that ``except`` catches."""
        spans = self._program.spans
        found = []
        for node in ast.walk(self._program.tree):
            if isinstance(node, ast.Try) and node.handlers:
                inside: set[int] = set()
                for statement in node.body:
                    inside.update(range(*spans[statement]))
                    for part in ast.walk(statement):
                        if isinstance(part, ast.Lambda | ast.FunctionDef):  # may be called somewhere else
                            inside.difference_update(range(*spans[part]))
                found.append(frozenset(inside))
        return found

    def _around(self, call: _Call) -> frozenset[Around]:
        around, todo, seen = set(call.around), [call.function], set()
        while todo:
            function = todo.pop()
            if function and function not in seen:
                seen.add(function)
                for outside, user in self._used_in.get(function, ()):
                    around |= outside
                    todo.append(user)
        return frozenset(around)

    # -------------------------------------------------------------- statements

    def block(self, statements: Sequence[ast.stmt], control: _Sources, around: frozenset[Around]) -> None:
        """Statements that run one after another. ``control`` is what decides whether they run."""
        for statement in statements:
            self._statement(statement, control, around)
            if self._may_leave(statement):  # then it also decides about everything after it
                control |= self._anywhere(statement)
                around |= {Around.EXIT} if self._anywhere(statement) else set()

    def _statement(self, node: ast.stmt, control: _Sources, around: frozenset[Around]) -> None:
        match node:
            case ast.Assign():
                self._value(node.value, control, around)
                for target in node.targets:
                    self._assign(target, node.value, control, around)
            case ast.AnnAssign():
                if node.value is not None:
                    self._value(node.value, control, around)
                    self._assign(node.target, node.value, control, around)
            case ast.AugAssign():
                self._value(node.value, control, around)
                self._assign(node.target, node.value, control, around)
                self._change(node.target, [node.value], control)  # `rows += [x]` changes the list itself
            case ast.If():
                self._value(node.test, control, around)
                inside = control | self._sources(node.test)
                self.block(node.body, inside, around | {Around.CONDITION})
                self.block(node.orelse, inside, around | {Around.CONDITION})
            case ast.For():
                self._loop(node, control, around)
            case ast.Try():
                self._try(node, control, around)
            case ast.With():
                self._with(node, control, around)
            case ast.FunctionDef():
                self._define(node, control, around)
            case ast.Return():
                if node.value is not None:
                    self._value(node.value, control, around)
                    self._names.flow(self._function, self._sources(node.value))
                    self._names.join({self._function, *self._means(node.value)})
                self._names.flow(self._function, control)
            case ast.Expr():
                self._value(node.value, control, around)
            case _:
                pass  # import, pass, break, continue

    def _loop(self, node: ast.For, control: _Sources, around: frozenset[Around]) -> None:
        self._value(node.iter, control, around)
        inside = control | self._sources(node.iter)
        if any(isinstance(inner, _LEAVING) for inner in ast.walk(node)):
            inside |= self._anywhere(node)  # how many rounds there are depends on what happens in them
        self._assign(node.target, node.iter, inside, around)
        self.block(node.body, inside, around | {Around.LOOP})
        self.block(node.orelse, inside, around | {Around.CONDITION})

    def _try(self, node: ast.Try, control: _Sources, around: frozenset[Around]) -> None:
        inside = control.union(*(self._anywhere(statement) for statement in node.body))
        self.block(node.body, inside, around)
        for handler in node.handlers:
            if handler.name:
                self._names.flow(handler.name, inside)
            self.block(handler.body, inside, around | {Around.CONDITION})
        self.block(node.orelse, inside, around | {Around.CONDITION})
        self.block(node.finalbody, control, around)

    def _with(self, node: ast.With, control: _Sources, around: frozenset[Around]) -> None:
        for item in node.items:
            self._value(item.context_expr, control, around)
            if item.optional_vars is not None:
                self._assign(item.optional_vars, item.context_expr, control, around)
                if is_open(item.context_expr, self._program.references) and isinstance(item.context_expr, ast.Call):
                    self._calls[item.context_expr].given[CONTENT] = frozenset(_written(item.optional_vars))
        self.block(node.body, control, around)

    def _define(self, node: ast.FunctionDef, control: _Sources, around: frozenset[Around]) -> None:
        for decorator in node.decorator_list:
            self._value(decorator, control, around)
        for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
            self._value(default, control, around)
            for name in _parameters(node.args):
                self._names.flow(name, self._sources(default))
                self._names.join({name, *self._means(default)})
        outer, self._function = self._function, node.name
        self._names.flow(_LEAVES + node.name, frozenset().union(*(self._anywhere(part) for part in node.body)))
        inside = frozenset({Around.SCHEDULE}) if node.decorator_list else frozenset[Around]()
        self.block(node.body, frozenset({_RUNS + node.name}), inside)
        self._function = outer

    def _assign(self, target: ast.expr, value: ast.expr, control: _Sources, around: frozenset[Around]) -> None:
        if isinstance(target, ast.Subscript):
            self._value(target.value, control, around)
            self._value(target.slice, control, around)
            self._change(target.value, [target.slice, value], control)
            return
        for name in _written(target):
            self._names.flow(name, self._sources(value) | control)
            self._names.join({name, *self._means(value)})
        for part in ast.walk(target):  # `a, rows[0] = ...`
            if isinstance(part, ast.Subscript):
                self._assign(part, value, control, around)

    def _change(self, changed: ast.expr, added: Iterable[ast.AST], control: _Sources) -> None:
        """Something is put into the list, dict or file that ``changed`` means."""
        names = self._means(changed)
        for node in added:
            self._names.change(names, self._sources(node))
            if names:
                self._names.join({*names, *self._means(node)})
        self._names.change(names, control)

    # -------------------------------------------------------------- expressions

    def _value(self, node: ast.AST, control: _Sources, around: frozenset[Around]) -> None:
        """Note the calls and changes inside an expression."""
        match node:
            case ast.Call():
                self._call(node, control, around)
            case ast.IfExp():
                self._value(node.test, control, around)
                inside = control | self._sources(node.test)
                for part in (node.body, node.orelse):
                    self._value(part, inside, around | {Around.CONDITION})
            case ast.BoolOp():
                for part in node.values:
                    self._value(part, control, around)
                    control |= self._sources(part)
                    around |= {Around.CONDITION}
            case ast.ListComp() | ast.SetComp() | ast.GeneratorExp() | ast.DictComp():
                self._comprehension(node, control, around)
            case ast.Lambda():
                self._lambda(node, frozenset({_ANYTHING}), control | {_ANYTHING}, around)
            case ast.Name() if node.id in self._functions:
                self._give_away(node.id, frozenset({_ANYTHING}), control | {_ANYTHING}, around)
            case _:
                for child in ast.iter_child_nodes(node):
                    self._value(child, control, around)

    def _comprehension(
        self,
        node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp,
        control: _Sources,
        around: frozenset[Around],
    ) -> None:
        for generator in node.generators:
            self._value(generator.iter, control, around)
            control |= self._sources(generator.iter)
            around |= {Around.LOOP}
            self._assign(generator.target, generator.iter, control, around)
            for condition in generator.ifs:
                self._value(condition, control, around)
                control |= self._sources(condition)
                around |= {Around.CONDITION}
        for part in (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,):
            self._value(part, control, around)

    def _lambda(self, node: ast.Lambda, given: _Sources, control: _Sources, around: frozenset[Around]) -> None:
        for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
            given |= self._sources(default)
        for name in _parameters(node.args):
            self._names.flow(name, given)
            self._names.join({name, *(source for source in given if isinstance(source, str) and source != _ANYTHING)})
        self._value(node.body, control | given, around | {Around.LOOP})

    def _give_away(self, function: str, given: _Sources, control: _Sources, around: frozenset[Around]) -> None:
        """A function of the script is a value here: somebody else calls it, with something out of ``given``."""
        self._note_use(function, control | given, around | {Around.LOOP})
        for name in _parameters(self._functions[function].args):
            self._names.flow(name, given)
            self._names.join({name, *(source for source in given if isinstance(source, str) and source != _ANYTHING)})

    def _note_use(self, function: str, control: _Sources, around: frozenset[Around]) -> None:
        self._names.flow(_RUNS + function, control)
        self._used_in.setdefault(function, set()).add((around, self._function))

    def _call(self, node: ast.Call, control: _Sources, around: frozenset[Around]) -> None:
        reference = self._program.references.get(node.func)
        if reference is not None and reference.kind in CALLS:
            self._calls[node] = _Call(self._given(node, reference.name), control, around, self._function)
        function = self._functions.get(node.func.id) if isinstance(node.func, ast.Name) else None
        parts = [*node.args, *(keyword.value for keyword in node.keywords)]
        others: _Sources = frozenset().union(*(self._sources(part) for part in parts))
        if function is not None:
            self._call_function(function, node, control, around)
        else:
            self._value(node.func, control, around)
            others |= self._sources(node.func)
        for part in parts:
            if isinstance(part, ast.Lambda):
                self._lambda(part, others, control, around)
            elif isinstance(part, ast.Name) and part.id in self._functions:
                self._give_away(part.id, others, control, around)
            else:
                self._value(part, control, around)
        if isinstance(node.func, ast.Attribute) and node.func.attr in CHANGING_METHODS:
            self._change(node.func.value, parts, control)
            opened = chained_open(node, self._program.references)
            if opened is not None and node.func.attr == WRITE_METHOD:
                self._calls[opened].given[CONTENT] = others

    def _call_function(
        self, function: ast.FunctionDef, node: ast.Call, control: _Sources, around: frozenset[Around]
    ) -> None:
        self._note_use(function.name, control, around)
        names = _parameters(function.args)
        plain = not any(isinstance(arg, ast.Starred) for arg in node.args) and all(k.arg for k in node.keywords)
        pairs = [*zip(names, node.args, strict=False), *((k.arg, k.value) for k in node.keywords if k.arg in names)]
        if not plain or function.args.vararg or function.args.kwarg:
            pairs = [(name, part) for name in names for part in (*node.args, *(k.value for k in node.keywords))]
        for name, part in pairs:
            if name is not None:
                self._names.flow(name, self._sources(part))
                self._names.join({name, *self._means(part)})

    def _given(self, node: ast.Call, tool: str) -> dict[str, _Sources]:
        """What flows into each parameter of a tool."""
        reference = self._program.references[node.func]
        names: tuple[str, ...] = SCHEDULE_PARAMETERS
        if reference.kind is NameKind.OPEN:
            names = OPEN_PARAMETERS
        elif reference.kind is NameKind.TOOL:
            names = self._tools.parameters(tool)
        named = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}
        given = {name: self._sources(value) for name, value in [*zip(names, node.args, strict=False), *named.items()]}
        spread: list[ast.AST] = [part for part in node.args if isinstance(part, ast.Starred)]
        spread += [keyword for keyword in node.keywords if keyword.arg is None]
        for part in spread:  # `tool(*values)`: any of them can be any parameter
            sources = self._sources(part)
            given = {name: given.get(name, _NOTHING) | sources for name in names}
        return given

    # -------------------------------------------------------------- what a value comes from

    def _sources(self, node: ast.AST) -> _Sources:
        """The names and tool calls a value depends on. What a tool was given is not followed: its result is new."""
        found: set[_Source] = set()
        todo = [node]
        while todo:
            part = todo.pop()
            if isinstance(part, ast.Call):
                reference = self._program.references.get(part.func)
                if reference is not None and reference.kind in CALLS:
                    found.add(part)
                    continue
            if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Load) and part not in self._program.references:
                found.add(part.id)
            todo.extend(ast.iter_child_nodes(part))
        return frozenset(found)

    def _means(self, node: ast.AST) -> set[str]:
        """The names whose list or dict a value may be, hold, or be a part of."""
        if isinstance(node, ast.JoinedStr | ast.Constant | ast.Compare | ast.UnaryOp):
            return set()
        if isinstance(node, ast.Name):
            return set() if node in self._program.references else {node.id}
        if isinstance(node, ast.Call):
            reference = self._program.references.get(node.func)
            if reference is not None and (reference.kind in CALLS or reference.name in _NEW_VALUES):
                return set()
            if isinstance(node.func, ast.Attribute) and node.func.attr in _NEW_TEXTS:
                return set()
        return {name for child in ast.iter_child_nodes(node) for name in self._means(child)}

    def _anywhere(self, node: ast.AST) -> _Sources:
        """Everything that can matter inside a statement, with what decides whether a function in it ends the script."""
        sources = self._sources(node)
        inside = {call for call in ast.walk(node) if call in self._calls and isinstance(call, ast.Call)}
        return (
            sources | inside | {_LEAVES + name for name in sources if isinstance(name, str) and name in self._functions}
        )

    def _may_leave(self, node: ast.AST, *, in_loop: bool = False) -> bool:
        """Whether a statement may end the block, the loop, the function or the script it is in."""
        if isinstance(node, ast.FunctionDef):
            return False
        reference = self._program.references.get(node)
        if isinstance(node, ast.Return) or (reference is not None and reference.kind is NameKind.ASK):
            return True
        if isinstance(node, ast.Break | ast.Continue):
            return not in_loop  # they go no further than their own loop
        if isinstance(node, ast.Name) and node.id in self._program.asking:
            return True
        in_loop = in_loop or isinstance(node, ast.For)
        return any(self._may_leave(child, in_loop=in_loop) for child in ast.iter_child_nodes(node))


def reads_file(node: ast.Call) -> bool:
    """Whether ``<device>.open(...)`` reads. The mode is a constant: the language check asks for that."""
    return open_mode(node) == READ_MODE


def _number(site: str) -> int:
    return int(site[1:])


def _parameters(arguments: ast.arguments) -> list[str]:
    every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    return [arg.arg for arg in (*every, *filter(None, (arguments.vararg, arguments.kwarg)))]


def _written(target: ast.expr) -> set[str]:
    return {node.id for node in ast.walk(target) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}

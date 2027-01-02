"""What stands around every tool call of a script, and which earlier calls it depends on (PAI-ORCH-044, section 5.1).

The answer decides the order of the steps and whether a step is marked as touched by untrusted data, so it may be too
careful and never too short. Which value a name can mean is worked out in ``variables.py``. A change of a list counts for
every name that may mean the same list, wherever it stands.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pai.planning.script.language import OPEN_PARAMETERS, READ_MODE, SCHEDULE_PARAMETERS, WRITE_METHOD
from pai.planning.script.library import CHANGING_METHODS
from pai.planning.script.models import CallSite, ToolNames
from pai.planning.script.program import CALLS, NameKind, Path, Program, chained_open, is_open, open_mode
from pai.planning.script.variables import Variables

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
    # ``reads`` and ``decided_by`` hold earlier places only, except in a loop: there a call can depend on itself or on a
    # later place, in the round before.

    @property
    def needs_round_before(self) -> bool:
        """Whether a round of it can depend on the round before: on a result of it, or on where it ended."""
        every = self.decided_by.union(*self.reads.values())
        return any(_number(name) >= _number(self.site.id) for name in every)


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
#: These give a new list with the parts of the one they were given.
_NEW_LISTS = frozenset({"sorted", "list", "reversed", "enumerate", "set", "tuple"})
#: These only look at the items through the function they are given: nothing gets into the list by it.
_PICKS = frozenset({"min", "max"})
_ORDERING = _PICKS | {"sorted"}
_SORT = "sort"
_NEW_TEXTS = frozenset(
    {"join", "strip", "lstrip", "rstrip", "split", "splitlines", "lower", "upper", "title", "replace", "strftime"}
    | {"startswith", "endswith", "isoformat", "count"}
)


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


class _Tie(StrEnum):
    """What the value of an expression has to do with the list or dict that a name in it means."""

    SAME = "same"  # `rows`
    PART = "part"  # `rows[0]`: inside it
    HOLDS = "holds"  # `[rows]`: it is inside the value
    SHARES = "shares"  # `rows[:3]`, `sorted(rows)`: a new list with parts of it
    ANY = "any"


_Ties = set[tuple[str, _Tie]]


class _Groups:
    """Names that belong together."""

    def __init__(self) -> None:
        self._next: dict[str, str] = {}

    def join(self, *names: str) -> None:
        """All of these are in one group."""
        first = min(roots := {self.of(name) for name in names})
        self._next.update(dict.fromkeys(roots - {first}, first))

    def of(self, name: str) -> str:
        """The name that stands for the group of ``name``."""
        while name in self._next:
            name = self._next[name]
        return name


@dataclass
class _Names:
    """What flows into which name, and which names may mean the same list or dict."""

    flows: dict[str, set[_Source]] = field(default_factory=dict)
    _changes: list[tuple[str, set[_Source], bool]] = field(default_factory=list)
    _same: _Groups = field(default_factory=_Groups)
    _linked: _Groups = field(default_factory=_Groups)  # the same, or a part of one can be a part of the other
    _inside: set[str] = field(default_factory=set)  # what they mean may also be reached through another name

    def flow(self, name: str, sources: Iterable[_Source]) -> None:
        """``name`` may get a value that depends on ``sources``."""
        self.flows.setdefault(name, set()).update(sources)

    def change(self, name: str, sources: Iterable[_Source], *, inside: bool) -> None:
        """What ``name`` means may be changed by something that depends on ``sources``; ``inside``: or a part of it."""
        self.flow(name, ())
        self._changes.append((name, set(sources), inside))

    def tie(self, name: str, ties: _Ties) -> None:
        """``name`` may get a value with these ties."""
        for other, tie in ties:
            self._linked.join(name, other)
            if tie is _Tie.SAME:
                self._same.join(name, other)
            if tie in (_Tie.PART, _Tie.ANY):
                self._inside.add(name)
            if tie in (_Tie.HOLDS, _Tie.ANY):
                self._inside.add(other)

    def solve(self, every_call: Iterable[ast.Call]) -> dict[str, frozenset[ast.Call]]:
        """The calls each name can depend on, through any number of steps."""
        inside = {self._same.of(name) for name in self._inside}
        by_same: dict[str, set[_Source]] = {}
        by_link: dict[str, set[_Source]] = {}
        for name, sources, part in self._changes:
            # `rows.append(f.name)` changes `rows` and not `f`, unless `rows` itself is inside something else.
            if part or self._same.of(name) in inside:
                by_link.setdefault(self._linked.of(name), set()).update(sources)
            else:
                by_same.setdefault(self._same.of(name), set()).update(sources)
        flows = {
            name: sources | by_same.get(self._same.of(name), set()) | by_link.get(self._linked.of(name), set())
            for name, sources in self.flows.items()
        }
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
        self._guarded = False  # a failed call here means that the rest of the block does not run
        self._functions = {node.name: node for node in ast.walk(program.tree) if isinstance(node, ast.FunctionDef)}
        self._variables = Variables(program.tree, self._functions.keys())
        for version, others in self._variables.may_be.items():
            self._names.flow(version, others)
            self._names.tie(version, {(other, _Tie.SAME) for other in others})
        self._used_in: dict[str, set[tuple[frozenset[Around], str]]] = {}  # function -> where it is used
        self._tried = self._used_in_try()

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
        sites = self._program.sites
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
                    decided_by=before(call.control, site, node) | _tried_before(path, handled, sites),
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

    def _used_in_try(self) -> set[str]:
        """The functions whose lines may run inside a ``try``, directly or through another function."""
        todo = [
            part
            for node in ast.walk(self._program.tree)
            if isinstance(node, ast.Try)
            for statement in node.body
            for part in ast.walk(statement)
        ]
        found: set[str] = set()
        while todo:
            part = todo.pop()
            if isinstance(part, ast.Name) and part.id in self._functions and part.id not in found:
                found.add(part.id)
                todo += [inner for line in self._functions[part.id].body for inner in ast.walk(line)]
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
            if self._guarded or self._may_leave(statement):  # then it also decides about everything after it
                control |= self._anywhere(statement)
                around |= {Around.EXIT} if self._anywhere(statement) else set()

    def _used_at_once(self, node: ast.stmt) -> _Sources:
        """The variables a statement reads before any block in it. In a ``try``, one without a value ends the block."""
        parts: list[ast.AST]
        match node:
            case ast.If():
                parts = [node.test]
            case ast.For():
                parts = [node.iter]
            case ast.With():
                parts = [item.context_expr for item in node.items]
            case ast.Try() | ast.FunctionDef():
                parts = []
            case _:
                parts = [node]
        found = frozenset[_Source]().union(*(self._sources(part) for part in parts))
        return frozenset(name for name in found if isinstance(name, str) and name not in self._functions)

    def _statement(self, node: ast.stmt, control: _Sources, around: frozenset[Around]) -> None:
        if self._guarded:
            control |= self._used_at_once(node)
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
                if isinstance(node.target, ast.Name):
                    self._names.flow(self._variables.of(node.target), self._sources(node.value) | control)
                else:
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
                    self._names.tie(self._function, self._ties(node.value))
                self._names.flow(self._function, control)
            case ast.Expr():
                self._value(node.value, control, around)
            case _:
                pass  # import, pass, break, continue

    def _loop(self, node: ast.For, control: _Sources, around: frozenset[Around]) -> None:
        self._value(node.iter, control, around)
        inside = control | self._sources(node.iter)
        if self._guarded:
            inside |= self._anywhere(node)  # how many rounds there are depends on what happens in them
        elif any(self._may_end_loop(statement) for statement in node.body):  # or on what decides about the `break`
            inside = inside.union(*(self._decides_leaving(part) for part in node.body if self._may_leave(part)))
        self._assign(node.target, node.iter, inside, around, each=True)
        self.block(node.body, inside, around | {Around.LOOP})
        self.block(node.orelse, inside, around | {Around.CONDITION})

    def _try(self, node: ast.Try, control: _Sources, around: frozenset[Around]) -> None:
        inside = control.union(*(self._anywhere(statement) for statement in node.body))
        outer, self._guarded = self._guarded, True
        self.block(node.body, control, around)
        self._guarded = outer
        for handler in node.handlers:
            if handler.name:
                self._names.flow(self._variables.of(handler), inside)
            self.block(handler.body, inside, around | {Around.CONDITION})
        self.block(node.orelse, inside, around | {Around.CONDITION})
        self.block(node.finalbody, control, around)

    def _with(self, node: ast.With, control: _Sources, around: frozenset[Around]) -> None:
        for item in node.items:
            self._value(item.context_expr, control, around)
            if item.optional_vars is not None:
                self._assign(item.optional_vars, item.context_expr, control, around)
                if is_open(item.context_expr, self._program.references) and isinstance(item.context_expr, ast.Call):
                    self._calls[item.context_expr].given[CONTENT] = frozenset(self._variables.written(item.optional_vars))
        self.block(node.body, control, around)

    def _define(self, node: ast.FunctionDef, control: _Sources, around: frozenset[Around]) -> None:
        for decorator in node.decorator_list:
            self._value(decorator, control, around)
        for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
            self._value(default, control, around)
            for name in map(self._variables.of, _parameters(node.args)):
                self._names.flow(name, self._sources(default))
                self._names.tie(name, self._ties(default))
        outer, self._function = self._function, node.name
        unguarded, self._guarded = self._guarded, node.name in self._tried
        self._names.flow(_LEAVES + node.name, frozenset().union(*(self._anywhere(part) for part in node.body)))
        inside = frozenset({Around.SCHEDULE}) if node.decorator_list else frozenset[Around]()
        self.block(node.body, frozenset({_RUNS + node.name}), inside)
        self._function, self._guarded = outer, unguarded

    def _assign(
        self,
        target: ast.expr,
        value: ast.expr,
        control: _Sources,
        around: frozenset[Around],
        *,
        each: bool = False,  # `for target in value`
    ) -> None:
        if isinstance(target, ast.Subscript):
            self._value(target.value, control, around)
            self._value(target.slice, control, around)
            self._change(target.value, [value], control | self._sources(target.slice))  # a key is never a list
            return
        ties = self._ties(value)
        if each or not isinstance(target, ast.Name):
            ties = _parts_of(ties)
        for name in self._variables.written(target):
            self._names.flow(name, self._sources(value) | control)
            self._names.tie(name, ties)
        for part in ast.walk(target):  # `a, rows[0] = ...`
            if isinstance(part, ast.Subscript):
                self._assign(part, value, control, around)

    def _change(self, changed: ast.expr, added: Iterable[ast.AST], control: _Sources) -> None:
        """Something is put into the list, dict or file that ``changed`` means."""
        sources = control.union(*(self._sources(node) for node in added))
        for name in self._means(changed):
            self._names.change(name, sources, inside=not isinstance(changed, ast.Name))
            for node in added:
                self._names.tie(name, _held(self._ties(node)))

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
        if self._guarded:  # a failed call ends it
            control |= self._anywhere(node)
        for generator in node.generators:
            self._value(generator.iter, control, around)
            control |= self._sources(generator.iter)
            around |= {Around.LOOP}
            self._assign(generator.target, generator.iter, control, around, each=True)
            for condition in generator.ifs:
                self._value(condition, control, around)
                control |= self._sources(condition)
                around |= {Around.CONDITION}
        for part in (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,):
            self._value(part, control, around)

    def _lambda(
        self,
        node: ast.Lambda,
        given: _Sources,
        control: _Sources,
        around: frozenset[Around],
        ties: _Ties | None = None,
    ) -> None:
        """``ties``: what its parameters have to do with the names of the script, when that is known."""
        for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
            given |= self._sources(default)
        for name in map(self._variables.of, _parameters(node.args)):
            self._names.flow(name, given)
            self._names.tie(name, _any_of(given) if ties is None else ties)
        self._value(node.body, control | given, around | {Around.LOOP})

    def _give_away(self, function: str, given: _Sources, control: _Sources, around: frozenset[Around]) -> None:
        """A function of the script is a value here: somebody else calls it, with something out of ``given``."""
        self._note_use(function, control | given, around | {Around.LOOP})
        for name in map(self._variables.of, _parameters(self._functions[function].args)):
            self._names.flow(name, given)
            self._names.tie(name, _any_of(given))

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
                self._lambda(part, others, control, around, self._ties_of_items(node))
            elif isinstance(part, ast.Name) and part.id in self._functions:
                self._give_away(part.id, others, control, around)
            else:
                self._value(part, control, around)
        if isinstance(node.func, ast.Attribute) and node.func.attr in CHANGING_METHODS:
            if node.func.attr == _SORT:  # the order changes, by what the key is made from
                self._change(node.func.value, (), control | others)
            else:
                self._change(node.func.value, parts, control)
            opened = chained_open(node, self._program.references)
            if opened is not None and node.func.attr == WRITE_METHOD:
                self._calls[opened].given[CONTENT] = others - {opened}  # the file itself is not part of the text

    def _ties_of_items(self, node: ast.Call) -> _Ties | None:
        """The ties of an item that ``sorted(rows, key=...)`` or ``rows.sort(key=...)`` hands to its function."""
        rows: ast.expr | None = None
        if isinstance(node.func, ast.Attribute) and node.func.attr == _SORT:
            rows = node.func.value
        elif isinstance(node.func, ast.Name) and node.func.id in _ORDERING and len(node.args) == 1:
            rows = node.args[0]
        return None if rows is None else {(name, _Tie.PART) for name in self._means(rows)}

    def _call_function(
        self, function: ast.FunctionDef, node: ast.Call, control: _Sources, around: frozenset[Around]
    ) -> None:
        self._note_use(function.name, control, around)
        parameters = {part.arg: self._variables.of(part) for part in _parameters(function.args)}
        names = list(parameters)
        plain = not any(isinstance(arg, ast.Starred) for arg in node.args) and all(k.arg for k in node.keywords)
        pairs = [*zip(names, node.args, strict=False), *((k.arg, k.value) for k in node.keywords if k.arg in names)]
        if not plain or function.args.vararg or function.args.kwarg:
            pairs = [(name, part) for name in names for part in (*node.args, *(k.value for k in node.keywords))]
        for name, part in pairs:
            if name is not None:
                self._names.flow(parameters[name], self._sources(part))
                self._names.tie(parameters[name], self._ties(part))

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
                found.add(self._variables.of(part))
            todo.extend(ast.iter_child_nodes(part))
        return frozenset(found)

    def _means(self, node: ast.AST) -> set[str]:
        """The names whose list or dict a value may be, hold, or be a part of."""
        if isinstance(node, ast.JoinedStr | ast.Constant | ast.Compare | ast.UnaryOp):
            return set()
        if isinstance(node, ast.Name):
            return set() if node in self._program.references else {self._variables.of(node)}
        if isinstance(node, ast.Call):
            reference = self._program.references.get(node.func)
            if reference is not None and (reference.kind in CALLS or reference.name in _NEW_VALUES):
                return set()
            if isinstance(node.func, ast.Attribute) and node.func.attr in _NEW_TEXTS:
                return set()
        return {name for child in ast.iter_child_nodes(node) for name in self._means(child)}

    def _ties(self, node: ast.AST) -> _Ties:
        """What the value of ``node`` has to do with the lists and dicts of the names in it."""
        match node:
            case ast.Name():
                return {(name, _Tie.SAME) for name in self._means(node)}
            case ast.IfExp():
                return self._ties(node.body) | self._ties(node.orelse)
            case ast.BoolOp():
                return {tie for part in node.values for tie in self._ties(part)}
            case ast.List() | ast.Tuple() | ast.Set():
                return {tie for part in node.elts for tie in _held(self._ties(part))}
            case ast.Dict():
                return {tie for part in node.values for tie in _held(self._ties(part))}
            case ast.Attribute() | ast.Subscript() if _is_path(node):
                tie = _Tie.SHARES if isinstance(node, ast.Subscript) and _is_slice(node.slice) else _Tie.PART
                return {(name, tie) for name in self._means(_root(node))}
            case ast.Call() if _picks_item(node) and _is_path(node.args[0]):
                return {(name, _Tie.PART) for name in self._means(_root(node.args[0]))}
            case ast.Call() if self._makes_new_list(node) and len(node.args) == 1 and _is_path(node.args[0]):
                return {(name, _Tie.SHARES) for name in self._means(_root(node.args[0]))}
            case _:
                return {(name, _Tie.ANY) for name in self._means(node)}

    def _makes_new_list(self, node: ast.Call) -> bool:
        """``sorted(rows, key=...)``. A name of the script is never a built-in function: the language check asks."""
        return isinstance(node.func, ast.Name) and node.func.id in _NEW_LISTS and node.func.id not in self._functions

    def _anywhere(self, node: ast.AST) -> _Sources:
        """Everything that can matter inside a statement, with what decides whether a function in it ends the script."""
        sources = self._sources(node)
        inside = {call for call in ast.walk(node) if call in self._calls and isinstance(call, ast.Call)}
        return (
            sources | inside | {_LEAVES + name for name in sources if isinstance(name, str) and name in self._functions}
        )

    def _decides_leaving(self, node: ast.AST) -> _Sources:
        """What decides whether a statement that may leave does so. For an ``if`` that is its condition: a call that is
        only made on the way out (``if name == x: remove(x); break``) decides nothing about it."""
        if isinstance(node, ast.Break | ast.Continue):
            return _NOTHING
        if not isinstance(node, ast.If):
            return self._anywhere(node)
        parts = (part for part in (*node.body, *node.orelse) if self._may_leave(part))
        return self._anywhere(node.test).union(*(self._decides_leaving(part) for part in parts))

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


    def _may_end_loop(self, node: ast.AST, *, inner: bool = False) -> bool:
        """Whether a statement of a loop may keep its next round from running. ``continue`` does not."""
        if isinstance(node, ast.FunctionDef | ast.Continue) or (inner and isinstance(node, ast.Break)):
            return False
        if isinstance(node, ast.Break) or not isinstance(node, ast.If | ast.For | ast.Try | ast.With):
            return self._may_leave(node)
        inner = inner or isinstance(node, ast.For)
        return any(self._may_end_loop(child, inner=inner) for child in ast.iter_child_nodes(node))


def _held(ties: _Ties) -> _Ties:
    """The ties of a list with this value in it."""
    after = {_Tie.SAME: _Tie.HOLDS, _Tie.PART: _Tie.SHARES}
    return {(name, after.get(tie, tie)) for name, tie in ties}


def _parts_of(ties: _Ties) -> _Ties:
    """The ties of one part of this value."""
    known = (_Tie.SAME, _Tie.PART, _Tie.SHARES)
    return {(name, _Tie.PART if tie in known else _Tie.ANY) for name, tie in ties}


def _any_of(sources: _Sources) -> _Ties:
    return {(source, _Tie.ANY) for source in sources if isinstance(source, str) and source != _ANYTHING}


def _picks_item(node: ast.Call) -> bool:
    """``max(rows, key=...)``: one of the items."""
    return isinstance(node.func, ast.Name) and node.func.id in _PICKS and len(node.args) == 1


def _is_path(node: ast.AST) -> bool:
    """``rows``, ``rows[0].tags``: a name and the way to a part of what it means."""
    while isinstance(node, ast.Attribute | ast.Subscript):
        node = node.value
    return isinstance(node, ast.Name)


def _root(node: ast.AST) -> ast.AST:
    while isinstance(node, ast.Attribute | ast.Subscript):
        node = node.value
    return node


def _is_slice(node: ast.AST) -> bool:
    return isinstance(node, ast.Slice)


def reads_file(node: ast.Call) -> bool:
    """Whether ``<device>.open(...)`` reads. The mode is a constant: the language check asks for that."""
    return open_mode(node) == READ_MODE


def _tried_before(path: Path, handled: Iterable[frozenset[int]], sites: Mapping[Path, CallSite]) -> frozenset[str]:
    """The earlier calls of the same ``try``: after a failed one Python goes to the ``except``."""
    found: set[str] = set()
    for numbers in handled:
        for level, number in enumerate(path):
            if number in numbers:
                found |= {
                    site.id
                    for other, site in sites.items()
                    if len(other) > level and other[:level] == path[:level] and other[level] in numbers
                }
    return frozenset(name for name in found if _number(name) < _number(sites[path].id))


def _number(site: str) -> int:
    return int(site[1:])


def _parameters(arguments: ast.arguments) -> list[ast.arg]:
    every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    return [*every, *filter(None, (arguments.vararg, arguments.kwarg))]

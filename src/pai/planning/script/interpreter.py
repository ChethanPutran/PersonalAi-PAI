"""Works out values of a checked script from the results known so far. It never runs a tool and never guesses.

A replay goes through the script from the top, like Python would. A tool call gives the result the host has for it, or a
missing value. Where the way through the script depends on a missing value, the replay goes on only if the answer does not
depend on it: what the open part could have changed becomes missing too, and when the wanted call itself could be in
there, the replay stops with "cannot be decided".

Two questions are asked this way: ``arguments_of`` (which arguments does this call get) and ``printed`` (what does the
script print). Both stop as soon as nothing that could follow matters, so a mistake further down does no harm.
"""

from __future__ import annotations

import ast
import io
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any

from pai.planning.script.dates import format_value
from pai.planning.script.errors import ScriptErrorCode, ScriptRunError, limit_error, script_error
from pai.planning.script.language import (
    MORE,
    OPEN_PARAMETERS,
    READ_MODE,
    SCHEDULE_PARAMETERS,
    WRITE_METHOD,
)
from pai.planning.script.library import (
    CHANGING_METHODS,
    FIELDS,
    KEY_PARAMETER,
    LIBRARY,
    METHODS,
    TAKE_A_FUNCTION,
    Function,
    NoEntriesError,
    items_of,
    run_function,
    run_method,
)
from pai.planning.script.models import (
    CallKey,
    Missing,
    MissingReason,
    PreparedCall,
    Printed,
    Replay,
    ScriptClock,
    ScriptFailure,
    ToolCall,
    ToolHost,
)
from pai.planning.script.operators import add_in_place, calculate, compare, get_item, set_item, unary
from pai.planning.script.program import (
    NameKind,
    Path,
    Program,
    Reference,
    chained_open,
    open_mode,
)
from pai.planning.script.regions import LOOP_EXITS, Exit, Region, Regions
from pai.planning.script.scopes import Nothing, Scope, ScriptFunction
from pai.planning.script.values import (
    CHANGEABLE,
    Meter,
    OpenFile,
    Record,
    ScriptDict,
    ScriptList,
    ScriptSet,
    Value,
    forget,
    give_out,
    missing_in,
    settled,
    take_in,
)

#: Blocks, calls and expressions inside each other while running. Python's own limit would depend on who calls us.
MAX_DEPTH = 150
CONTENT = "content"
DEFAULT_FAILURE_MESSAGE = "the tool failed"
#: The number of a call the script does not spell out itself: ``key=`` of ``sorted``, the function of ``map``.
_CALLBACK = -1

#: Mistakes Python itself finds in an operation, and how they are told. Never the value: it may be somebody else's text.
_ERROR_TEXTS: dict[type[Exception], str] = {
    KeyError: "KeyError: a name is not in the dict",
    IndexError: "IndexError: the list or text has no such position",
    ZeroDivisionError: "ZeroDivisionError: division by zero",
    OverflowError: "OverflowError: a number or date is out of range",
    TypeError: "TypeError: an operation does not work with this kind of value",
    NoEntriesError: "ValueError: nothing fits, the list is empty",
    ValueError: "ValueError: a value does not fit, for example text that is not a number",
    AttributeError: "AttributeError: the value has no such field",
}
_PYTHON_ERRORS = (ArithmeticError, TypeError, ValueError, LookupError, AttributeError)


class _SignalError(Exception):
    """Leaves a part of the script. Never an error for the caller."""


class _BreakSignal(_SignalError):
    pass


class _ContinueSignal(_SignalError):
    pass


class _ReturnSignal(_SignalError):
    def __init__(self, value: Value) -> None:
        super().__init__()
        self.value = value


class _FinishedSignal(_SignalError):
    """Nothing that could follow changes the answer."""


class _ToolFailedSignal(_SignalError):
    """A failed result was used inside ``try``."""

    def __init__(self, cause: Missing) -> None:
        super().__init__()
        self.cause = cause


class _UncertainSignal(_SignalError):
    """Python might have left at this point, in one of the ways in ``exits``."""

    def __init__(self, exits: Iterable[Exit], cause: Missing) -> None:
        super().__init__()
        self.exits = set(exits)
        self.cause = cause


class _UndecidedError(ScriptRunError):
    """Whether the wanted call is made depends on a missing value."""

    def __init__(self, cause: Missing) -> None:
        super().__init__(
            ScriptErrorCode.UNDECIDED,
            f"it cannot be decided whether this runs: that needs the result of {cause.source.site}",
        )
        self.cause = cause


def arguments_of(program: Program, site: str, host: ToolHost, clock: ScriptClock) -> Replay | ScriptFailure:
    """Work out the arguments of every call made at one place of the script.

    Args:
        program: The checked script.
        site: Id of the place, from ``program.calls``.
        host: Gives the results known so far.
        clock: The start time of the plan.

    Returns:
        One entry per call that is made, none when the call is not needed; or why that cannot be said.

    Raises:
        ValueError: The program has no such place.
    """
    wanted = frozenset(path for path, call in program.sites.items() if call.id == site)
    if not wanted:
        raise ValueError(f"the script has no call {site}")
    interpreter = _Interpreter(program, host, clock, wanted, printing=False)
    return interpreter.run() or Replay(runs=interpreter.runs)


def printed(program: Program, host: ToolHost, clock: ScriptClock) -> Printed | ScriptFailure:
    """Work out what the script prints. A print that needs a missing value is left out and its reason listed."""
    interpreter = _Interpreter(program, host, clock, program.outputs, printing=True)
    return interpreter.run() or Printed(
        text="".join(interpreter.printed),
        question=interpreter.question,
        more=interpreter.more,
        missing=interpreter.not_printed,
        has_data=interpreter.printed_data,
    )


class _Interpreter:
    """One replay."""

    def __init__(
        self, program: Program, host: ToolHost, clock: ScriptClock, wanted: frozenset[Path], *, printing: bool
    ) -> None:
        self.meter = Meter(program.limits)
        self.clock = clock
        self.runs: list[PreparedCall] = []
        self.printed: list[str] = []
        self.not_printed: list[Missing] = []
        self.question: str | None = None
        self.more: str | None = None
        self.printed_data = False
        self._program = program
        self._regions = Regions(program)
        self._host = host
        self._wanted = wanted
        self._printing = printing
        self._scope = Scope()
        self._scopes = [self._scope]  # all there ever were: a function remembers the one it was made in
        self._hidden: dict[int, Value] = {}  # by id; see `_hide`
        self._depth = 0
        self._functions_open = 0
        self._tries = 0
        self._rounds: list[int] = []
        # Where we are: the calls that led here, and the wanted places that can be reached through them.
        self._path: Path = ()
        self._here: Sequence[Path] = tuple(wanted)
        self._later = False  # a wanted place may still come after the current statement
        self._statement: ast.AST = program.tree
        self._ticks = 0
        self._reached: dict[Path, int] = {}  # wanted place -> when it was last reached

    def run(self) -> ScriptFailure | None:
        """Go through the script. Returns why that was not possible, ``None`` when the answer is there."""
        try:
            self._run_block(self._program.tree.body)
        except (_FinishedSignal, _UncertainSignal):
            return None
        except ScriptRunError as err:
            cause = err.cause if isinstance(err, _UndecidedError) else None
            return ScriptFailure(code=err.code, line=max(err.line, 1), text=err.text, cause=cause)
        except (RecursionError, MemoryError):
            return ScriptFailure(code=ScriptErrorCode.LIMIT, line=1, text="the script is nested too deeply")
        return None

    # -------------------------------------------------------------- which places can still be reached

    def _between(self, start: int, end: int) -> bool:
        level = len(self._path)
        return any(start <= path[level] < end for path in self._here)

    def _reaches(self, nodes: Iterable[ast.AST]) -> bool:
        """Whether a wanted place is inside ``nodes``, when they run from here."""
        return bool(self._here) and any(self._between(*self._program.spans[node]) for node in nodes)

    def _not_reached_since(self, node: ast.AST, tick: int) -> bool:
        level = len(self._path)
        start, end = self._program.spans[node]
        return any(start <= path[level] < end and self._reached.get(path, -1) < tick for path in self._here)

    def _reach(self, place: Path) -> None:
        self._ticks += 1
        self._reached[place] = self._ticks

    # -------------------------------------------------------------- parts whose way is not known

    def _skip(self, nodes: Sequence[ast.AST], cause: Missing) -> set[Exit]:
        """Leave out nodes that may or may not run. Returns how they could have ended more than themselves."""
        if self._reaches(nodes):
            # What failed in one round of a loop matters to that round only.
            if cause.reason is not MissingReason.FAILED or not (self._rounds and cause.source.round) or self._printing:
                raise _UndecidedError(cause)
            self._leave_gaps(nodes, cause)
        self._forget(nodes, cause)
        return set(self._regions.of(nodes).exits)

    def _leave_gaps(self, nodes: Iterable[ast.AST], cause: Missing) -> None:
        """Note for every wanted call in ``nodes`` that nobody will know whether this round makes it."""
        level = len(self._path)
        for start, end in [self._program.spans[node] for node in nodes]:
            for path in self._here:
                if start <= path[level] < end:
                    site = self._program.sites[path]
                    key = CallKey(site=site.id, round=tuple(self._rounds))
                    self.runs.append(
                        PreparedCall(key=key, tool=site.tool, line=site.line, arguments={}, undecided=cause)
                    )
                    self._reach(path)

    def _skip_for_good(self, nodes: Sequence[ast.AST], cause: Missing) -> None:
        """``_skip``; when the nodes could have left this part of the script, leave it as "perhaps"."""
        exits = self._skip(nodes, cause)
        if exits:
            raise _UncertainSignal(exits, cause)

    def _forget(self, nodes: Sequence[ast.AST], cause: Missing) -> None:
        """Everything ``nodes`` could set or change is not known any more."""
        region = self._regions.of(nodes)
        self._change_by(region, self._scope, frozenset(), cause, set())
        # A name set in there may afterwards stand for anything that was used in there, or for what it was before.
        self._hide(*(self._scope.find(name) for name in region.used | region.assigned))
        for name in region.assigned:
            self._scope.set(name, cause)

    def _change_by(
        self, region: Region, scope: Scope, own: frozenset[str], cause: Missing, seen: set[ScriptFunction]
    ) -> bool:
        """Forget what a region could change, and the functions it uses. ``own``: names that only live in there.

        Returns:
            Whether it may change what it is given: one of its own names is changed.
        """
        functions = [scope.find(name) for name in region.used - own]
        called = [scope.find(name) if name not in own else Nothing for name in region.called]
        if region.anything or any(found is Nothing or type(settled(found)) is Missing for found in called):
            self._change_everything(cause)
            return True
        for names, inside in ((region.changed, False), (region.changed_inside, True)):
            for name in names - own:
                self._change(scope.find(name), cause, inside=inside)
        if self._change_by_functions(functions, cause, seen):
            for value in [scope.find(name) for name in region.used - own]:
                if not isinstance(value, ScriptFunction):  # those were asked above
                    self._change(value, cause, inside=True)
            self._change_hidden(cause)
            return True
        return bool(own & (region.changed | region.changed_inside))

    def _change_by_functions(self, functions: Iterable[Value], cause: Missing, seen: set[ScriptFunction]) -> bool:
        """Forget what the functions could change. Returns whether one may change its arguments."""
        changes_arguments = False
        for function in functions:
            if not isinstance(function, ScriptFunction) or function in seen:
                continue
            seen.add(function)
            self.meter.charge()
            region = self._regions.of(_body_of(function))
            if self._change_by(region, function.scope, function.own, cause, seen):
                changes_arguments = True
                for default in function.defaults.values():
                    self._change(default, cause, inside=True)
            self._hide(*function.defaults.values(), *(function.scope.find(name) for name in region.used))
        return changes_arguments

    # A missing value can stand for a list or dict that is known under another name: `(a if x else b).append(1)`. The
    # replay remembers which ones are possible, and a change through a missing value makes all of them missing.

    def _hide(self, *values: Value) -> None:
        """From now on a missing value may stand for these values or hold them."""
        for value in values:
            if type(value) in CHANGEABLE or type(value) is tuple:
                self._hidden[id(value)] = value

    def _change(self, value: Value, cause: Missing, *, inside: bool) -> None:
        """``value`` may have been changed in an unknown way; ``inside``: or something in it."""
        if inside and isinstance(value, ScriptFunction):  # a part of what the function returns
            self._change_everything(cause)
            return
        met_unknown = forget(value, cause, inside=inside, meter=self.meter)
        self._hide(value)
        if type(value) is Missing or (inside and met_unknown):
            self._change_hidden(cause)

    def _change_hidden(self, cause: Missing, kinds: Collection[type] = CHANGEABLE) -> None:
        """Something was changed through a missing value."""
        for value in list(self._hidden.values()):
            forget(value, cause, inside=True, meter=self.meter, kinds=kinds)

    def _change_everything(self, cause: Missing) -> None:
        """A function may have run of which nothing is known."""
        for scope in self._scopes:
            self._hide(*scope.values())
        self._change_hidden(cause)

    def _lost(self, cause: Missing, args: Iterable[Value], *functions: Value) -> Missing:
        """An operation has no result because of ``cause``: it may have been one of ``args`` or hold them.

        ``functions`` are those the operation would have called.
        """
        args = list(args)
        self._hide(*args)
        if any(type(function) is Missing for function in functions):
            self._change_everything(cause)
        elif self._change_by_functions(functions, cause, set()):
            for value in args:
                self._change(value, cause, inside=True)
        return cause

    def _holder(self, node: ast.expr, value: Value) -> Value:
        """What a change of ``value`` changes: a list that is not known is still that one list and no other."""
        if type(value) is Missing and isinstance(node, ast.Name) and node not in self._program.references:
            return self._scope.find(node.id)
        return value

    def _used(self, value: Value) -> Value:
        """A value the script now works with. Inside ``try`` a missing one is where Python would leave the block."""
        value = settled(value)
        if self._tries and type(value) is Missing:
            if value.reason is MissingReason.FAILED:
                raise _ToolFailedSignal(value)
            raise _UncertainSignal({Exit.RAISE}, value)
        return value

    def _missing_inside(self, *values: Value) -> Missing | None:
        return missing_in([found for found in map(self.meter.walk, values) if found is not None])

    # -------------------------------------------------------------- statements

    def _run_block(self, statements: Sequence[ast.stmt]) -> None:
        if not statements:
            return
        outer = self._later
        spans = self._program.spans
        end = spans[statements[-1]][1]
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise limit_error("the script is nested too deeply")
        try:
            for position, statement in enumerate(statements):
                more = outer or self._between(spans[statement][1], end)
                self._later = more
                tick = self._ticks + 1
                try:
                    self._run_statement(statement)
                except _UncertainSignal as signal:
                    self._leave_open(statement, statements[position + 1 :], tick, signal)
                    raise
                if not more:
                    raise _FinishedSignal
        finally:
            self._depth -= 1
            self._later = outer

    def _leave_open(self, statement: ast.stmt, rest: Sequence[ast.stmt], tick: int, signal: _UncertainSignal) -> None:
        """``statement`` perhaps left the block: what comes after it may or may not run."""
        if not isinstance(statement, _WITH_BLOCKS):
            if self._not_reached_since(statement, tick):
                raise _UndecidedError(signal.cause)
            signal.exits |= self._regions.of([statement]).exits  # `return <missing>` raises or returns
        self._forget([statement], signal.cause)
        signal.exits |= self._skip(rest, signal.cause)

    def _run_statement(self, statement: ast.stmt) -> None:
        self.meter.charge()
        self._statement = statement
        try:
            _STATEMENTS[type(statement)](self, statement)
        except ScriptRunError as err:
            err.line = err.line or statement.lineno
            raise
        except _PYTHON_ERRORS as err:
            text = next((text for kind, text in _ERROR_TEXTS.items() if isinstance(err, kind)), type(err).__name__)
            raise ScriptRunError(ScriptErrorCode.SCRIPT_ERROR, text, line=statement.lineno) from err

    def _head(self, node: ast.expr, statement: ast.stmt, blocks: Sequence[ast.AST]) -> Value:
        """The value a statement with blocks starts from. Perhaps leaving here leaves the blocks out as well."""
        tick = self._ticks + 1
        try:
            return self.value_of(node)
        except _UncertainSignal as signal:
            if self._not_reached_since(node, tick) or self._reaches(blocks):
                raise _UndecidedError(signal.cause) from signal
            signal.exits |= self._regions.of([statement]).exits
            raise

    def _run_expression(self, node: ast.Expr) -> None:
        self.value_of(node.value)

    def _run_assign(self, node: ast.Assign) -> None:
        value = self.value_of(node.value)
        for target in node.targets:
            self._bind(target, value)

    def _run_annotated(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._bind(node.target, self.value_of(node.value))

    def _run_augmented(self, node: ast.AugAssign) -> None:
        operator = type(node.op)
        # The value is set below, also when it is not known: a list stays the same list.
        if isinstance(node.target, ast.Name):
            old = self._scope.get(node.target.id)
            self._used(old)
            self._scope.set(node.target.id, self._used(self._in_place(operator, old, self.value_of(node.value))))
        elif isinstance(node.target, ast.Subscript):
            container = self._holder(node.target.value, self.value_of(node.target.value))
            key = self._key(node.target.slice)
            old = self._item(container, key)
            self._used(old)
            self._set_item(container, key, self._used(self._in_place(operator, old, self.value_of(node.value))))

    def _in_place(self, operator: type[ast.operator], old: Value, right: Value) -> Value:
        """``old <operator>= right``. A list, dict or set changes itself, for every name it has."""
        missing = missing_in((old, right))
        if type(old) is Missing:
            self._change_hidden(old, _CHANGED_IN_PLACE.get(operator, ()))
        elif missing is not None:
            self._change(old, missing, inside=False)
        if missing is not None:
            return self._lost(missing, (old, right))
        if type(old) is ScriptList and operator is ast.Add:
            add_in_place(self.meter, old, items_of(self, right))
            return old
        if isinstance(old, ScriptDict) and operator is ast.BitOr:
            return self._run_method(METHODS[ScriptDict]["update"], old, [right], {}) or old
        new = self._calculate(operator, old, right)
        if type(old) is ScriptList and type(new) is ScriptList:
            old[:] = new
            return old
        if type(old) is ScriptSet and type(new) is ScriptSet:
            old.items = new.items
            return old
        return new

    def _run_if(self, node: ast.If) -> None:
        blocks = [*node.body, *node.orelse]
        condition = self._head(node.test, node, blocks)
        if type(condition) is Missing:
            self._skip_for_good(blocks, condition)
        else:
            self._run_block(node.body if condition else node.orelse)

    def _run_for(self, node: ast.For) -> None:
        later = self._later
        value = self._head(node.iter, node, [*node.body, *node.orelse])
        if type(value) is Missing:
            self._end_loop(node, set(), value, more_rounds=True)
            return
        # A list is gone through as it is at each round, like in Python: the loop may add to it.
        items = value if type(value) is ScriptList else items_of(self, value)
        position = 0
        while position < len(items):
            if type(items) is ScriptList and items.unknown is not None:
                self._end_loop(node, {Exit.BREAK}, items.unknown, more_rounds=True)
                return
            self._later = later or self._reaches([*node.body, *node.orelse])
            self._rounds.append(position)
            try:
                self._bind(node.target, items[position])
                self._run_block(node.body)
            except _BreakSignal:
                return
            except _ContinueSignal:
                pass
            except _UncertainSignal as signal:
                if signal.exits != {Exit.CONTINUE}:
                    self._end_loop(node, signal.exits, signal.cause, more_rounds=position + 1 < len(items))
                    return
            finally:
                self._rounds.pop()
                self._later = later
            position += 1
        self._run_block(node.orelse)

    def _end_loop(self, node: ast.For, exits: set[Exit], cause: Missing, *, more_rounds: bool) -> None:
        """The loop perhaps ended here: further rounds and its ``else`` may or may not run."""
        left = exits - LOOP_EXITS
        if more_rounds:
            left |= self._skip(node.body, cause) - LOOP_EXITS
            self._forget([node], cause)
        left |= self._skip(node.orelse, cause)
        if left:
            raise _UncertainSignal(left, cause)

    def _run_break(self, _node: ast.Break) -> None:
        raise _BreakSignal

    def _run_continue(self, _node: ast.Continue) -> None:
        raise _ContinueSignal

    def _run_pass(self, _node: ast.AST) -> None:
        """Nothing to do: ``pass``, and an import, which the check has turned into names already."""

    def _run_function(self, node: ast.FunctionDef) -> None:
        if (
            node.decorator_list
        ):  # a schedule: the call is "make it", the function runs at its time as a script of its own
            for decorator in node.decorator_list:
                self.value_of(decorator)
            return
        self._scope.set(node.name, self._function(node.name, node, self._regions.of(node.body).assigned))

    def _run_return(self, node: ast.Return) -> None:
        raise _ReturnSignal(self.value_of(node.value) if node.value is not None else None)

    def _run_try(self, node: ast.Try) -> None:
        later = self._later
        self._later = later or self._reaches(node.finalbody)
        left: _SignalError | None = None
        try:
            self._run_guarded(node)
        except (_BreakSignal, _ContinueSignal, _ReturnSignal, _ToolFailedSignal, _UncertainSignal) as signal:
            left = signal
        finally:
            self._later = later
        self._run_block(node.finalbody)
        if left is not None:
            raise left

    def _run_guarded(self, node: ast.Try) -> None:
        later, guarded = self._later, bool(node.handlers)
        others: list[ast.AST] = [*node.handlers, *node.orelse]
        self._later = later or self._reaches(others)
        self._tries += guarded
        failure: Missing | None = None
        open_exits: _UncertainSignal | None = None
        try:
            self._run_block(node.body)
        except _ToolFailedSignal as signal:
            if not guarded:
                raise
            failure = signal.cause
        except _UncertainSignal as signal:
            open_exits = signal
        finally:
            self._tries -= guarded
            self._later = later
        if open_exits is not None:
            exits = (open_exits.exits - {Exit.RAISE}) if guarded else open_exits.exits
            exits |= self._skip(others, open_exits.cause)
            if exits:
                raise _UncertainSignal(exits, open_exits.cause)
        elif failure is None:
            self._run_block(node.orelse)
        else:
            self._handle(node.handlers[0], failure)

    def _handle(self, handler: ast.ExceptHandler, failure: Missing) -> None:
        if handler.name is not None:
            self._scope.set(handler.name, self.meter.made(failure.message or DEFAULT_FAILURE_MESSAGE))
        try:
            self._run_block(handler.body)
        finally:
            if handler.name is not None:
                self._scope.remove(handler.name)

    def _run_with(self, node: ast.With) -> None:
        later = self._later
        written: list[tuple[ast.Call, Value, OpenFile]] = []
        tick = self._ticks + 1
        try:
            for item in node.items:
                if not isinstance(item.context_expr, ast.Call):
                    raise TypeError("only a file can be opened")
                path, opened = self._open(item.context_expr)
                if isinstance(opened, OpenFile) and opened.mode != READ_MODE:
                    written.append((item.context_expr, path, opened))
                if item.optional_vars is not None:
                    self._bind(item.optional_vars, opened)
        except _UncertainSignal as signal:
            if any(self._not_reached_since(item, tick) for item in node.items) or self._reaches(node.body):
                raise _UndecidedError(signal.cause) from signal
            signal.exits |= self._regions.of(node.body).exits
            raise
        self._later = later or self._reaches([call for call, _path, _opened in written])
        left: _SignalError | None = None
        try:
            self._run_block(node.body)
        except (_BreakSignal, _ContinueSignal, _ReturnSignal) as signal:
            left = signal
        except _UncertainSignal as signal:
            if signal.exits & {Exit.RAISE, Exit.ASK}:
                # Python may never come to the end of the block, and then PAI writes no half-finished file.
                self._skip([call for call, _path, _opened in written], signal.cause)
                raise
            left = signal
            for _call, _path, opened in written:
                opened.unknown = signal.cause
        finally:
            self._later = later
        for call, path, opened in reversed(written):
            self._used(self._close(call, path, opened))
        if left is not None:
            raise left

    # -------------------------------------------------------------- giving names a value

    def _bind(self, target: ast.expr, value: Value) -> None:
        if isinstance(target, ast.Name):
            self._scope.set(target.id, value)
        elif isinstance(target, ast.Subscript):
            container = self._holder(target.value, self.value_of(target.value))
            self._set_item(container, self._key(target.slice), value)
        elif isinstance(target, ast.Tuple | ast.List):
            self._unpack(target.elts, settled(value))
        else:
            raise TypeError("cannot give this a value")

    def _unpack(self, targets: Sequence[ast.expr], value: Value) -> None:
        if type(value) is Missing:
            for target in targets:
                self._bind(target.value if isinstance(target, ast.Starred) else target, value)
            return
        items = items_of(self, value)
        star = next((number for number, target in enumerate(targets) if isinstance(target, ast.Starred)), None)
        if star is None:
            if len(items) != len(targets):
                raise ValueError("another number of values than names")
            pairs = list(zip(targets, items, strict=True))
        else:
            after = len(targets) - star - 1
            if len(items) < star + after:
                raise ValueError("fewer values than names")
            end = len(items) - after
            starred = targets[star]
            pairs = [
                *zip(targets[:star], items[:star], strict=True),
                (starred.value if isinstance(starred, ast.Starred) else starred, ScriptList(items[star:end])),
                *zip(targets[star + 1 :], items[end:], strict=True),
            ]
        for target, item in pairs:
            self._bind(target, item)

    def _set_item(self, container: Value, key: Value, value: Value) -> None:
        missing = missing_in((container,)) or self._missing_inside(key)
        if missing is not None:
            self._change(container, missing, inside=False)
            self._hide(value)
            return
        set_item(self.meter, container, key, value)

    # -------------------------------------------------------------- expressions

    def value_of(self, node: ast.expr) -> Value:
        """The value of an expression, or the reason it is missing."""
        self.meter.charge()
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise limit_error("the script is nested too deeply")
        try:
            return self._used(_EXPRESSIONS[type(node)](self, node))
        finally:
            self._depth -= 1

    def _constant(self, node: ast.Constant) -> Value:
        return node.value

    def _named(self, reference: Reference) -> Value:
        if reference.kind is NameKind.LIBRARY:
            return LIBRARY[reference.name]
        return take_in(self._host.constant(reference.name), self.meter, self.clock.zone)

    def _name(self, node: ast.Name) -> Value:
        reference = self._program.references.get(node)
        return self._scope.get(node.id) if reference is None else self._named(reference)

    def _attribute(self, node: ast.Attribute) -> Value:
        reference = self._program.references.get(node)
        if reference is not None:
            return self._named(reference)
        value = self.value_of(node.value)
        if type(value) is Missing:
            return value
        if type(value) is Record and node.attr in value:
            return value[node.attr]
        if node.attr in FIELDS.get(type(value), ()):
            return getattr(value, node.attr)
        if node.attr in METHODS.get(type(value), ()):
            raise script_error(f"`{node.attr}` has to be called: {node.attr}()")
        raise script_error(f"there is no field `{node.attr}`")

    def _key(self, node: ast.expr) -> Value:
        """What is between ``[`` and ``]``."""
        if not isinstance(node, ast.Slice):
            return self.value_of(node)
        bounds = [self.value_of(part) if part is not None else None for part in (node.lower, node.upper, node.step)]
        return missing_in(bounds) or slice(*bounds)

    def _subscript(self, node: ast.Subscript) -> Value:
        return self._item(self.value_of(node.value), self._key(node.slice))

    def _item(self, container: Value, key: Value) -> Value:
        missing = missing_in((container, key)) or self._missing_inside(key)
        return get_item(self.meter, container, key) if missing is None else self._lost(missing, (container,))

    def _binary(self, node: ast.BinOp) -> Value:
        return self._calculate(type(node.op), self.value_of(node.left), self.value_of(node.right))

    def _calculate(self, operator: type[ast.operator], left: Value, right: Value) -> Value:
        missing = missing_in((left, right))
        if missing is None and type(left) is ScriptSet and type(right) is ScriptSet:
            missing = self._missing_inside(left, right)  # the entries are looked up again
        return calculate(self.meter, operator, left, right) if missing is None else self._lost(missing, (left, right))

    def _unary(self, node: ast.UnaryOp) -> Value:
        value = self.value_of(node.operand)
        return value if type(value) is Missing else unary(type(node.op), value)

    def _bool(self, node: ast.BoolOp) -> Value:
        ends_on = isinstance(node.op, ast.Or)
        value: Value = None
        for position, part in enumerate(node.values):
            value = self.value_of(part)
            if type(value) is Missing:
                self._skip_for_good(node.values[position + 1 :], value)
                break
            if bool(value) is ends_on:
                break
        return value

    def _compare(self, node: ast.Compare) -> Value:
        left = self.value_of(node.left)
        for position, (operator, side) in enumerate(zip(node.ops, node.comparators, strict=True)):
            right = self.value_of(side)
            missing = missing_in((left, right))
            if missing is None and not isinstance(operator, ast.Is | ast.IsNot):
                missing = self._missing_inside(left, right)
            if missing is not None:
                self._skip_for_good(node.comparators[position + 1 :], missing)
                return missing
            if not compare(type(operator), left, right):
                return False
            left = right
        return True

    def _if_expression(self, node: ast.IfExp) -> Value:
        condition = self.value_of(node.test)
        if type(condition) is Missing:
            self._skip_for_good([node.body, node.orelse], condition)
            return condition
        return self.value_of(node.body if condition else node.orelse)

    def _joined(self, node: ast.JoinedStr) -> Value:
        parts = [self.value_of(part) for part in node.values]  # all of them: a later part can hold a call
        missing = missing_in(parts)
        if missing is not None:
            return missing
        self.meter.chars(sum(map(len, parts)))
        return self.meter.made("".join(parts))

    def _formatted(self, node: ast.FormattedValue) -> Value:
        value = self.value_of(node.value)
        spec = self.value_of(node.format_spec) if node.format_spec is not None else ""
        missing = missing_in((value, spec)) or self._missing_inside(value)
        if missing is not None:
            return missing
        self._note_data(value)
        if node.conversion in _CONVERSIONS:
            value = _CONVERSIONS[node.conversion](value)
        return self.meter.made(format_value(value, spec, self.meter.limits))

    def _list(self, node: ast.List) -> Value:
        return self.meter.made(ScriptList([self.value_of(item) for item in node.elts]))

    def _tuple(self, node: ast.Tuple) -> Value:
        return tuple([self.value_of(item) for item in node.elts])

    def _set(self, node: ast.Set) -> Value:
        items = [self.value_of(item) for item in node.elts]
        return self._missing_inside(*items) or self.meter.made(ScriptSet(items))

    def _dict(self, node: ast.Dict) -> Value:
        pairs = [
            (self.value_of(key), self.value_of(value))
            for key, value in zip(node.keys, node.values, strict=True)
            if key is not None
        ]
        missing = self._missing_inside(*(key for key, _value in pairs))
        if missing is not None:
            return self._lost(missing, (value for _key, value in pairs))
        return self.meter.made(ScriptDict(pairs))

    def _lambda(self, node: ast.Lambda) -> Value:
        return self._function("<lambda>", node, ())

    def _function(self, name: str, node: ast.FunctionDef | ast.Lambda, assigned: Iterable[str]) -> ScriptFunction:
        arguments = node.args
        positional = [*arguments.posonlyargs, *arguments.args]
        with_default = positional[len(positional) - len(arguments.defaults) :]
        defaults = {
            arg.arg: self.value_of(value)
            for arg, value in (
                *zip(with_default, arguments.defaults, strict=True),
                *zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True),
            )
            if value is not None
        }
        own = frozenset((*assigned, *(arg.arg for arg in (*positional, *arguments.kwonlyargs))))
        self._hide(*defaults.values())  # no name holds them, yet every call gets the same ones
        return ScriptFunction(name=name, node=node, scope=self._scope, own=own, defaults=defaults)

    # -------------------------------------------------------------- comprehensions

    def _list_comprehension(self, node: ast.ListComp | ast.GeneratorExp) -> Value:
        made = ScriptList()

        def add() -> None:
            add_in_place(self.meter, made, [self.value_of(node.elt)])

        missing = self._comprehend(node, [node.elt], add)
        return self.meter.made(made) if missing is None else self._lost(missing, (made,))

    def _set_comprehension(self, node: ast.SetComp) -> Value:
        made = ScriptSet()

        def add() -> Missing | None:
            item = self.value_of(node.elt)
            missing = self._missing_inside(item)
            if missing is None:
                self.meter.entries(len(made) + 1)
                made.items[item] = None
            return missing

        return self._comprehend(node, [node.elt], add) or self.meter.made(made)

    def _dict_comprehension(self, node: ast.DictComp) -> Value:
        made = ScriptDict()

        def add() -> Missing | None:
            key, value = self.value_of(node.key), self.value_of(node.value)
            missing = self._missing_inside(key)
            if missing is None:
                set_item(self.meter, made, key, value)
            else:
                self._hide(value)
            return missing

        missing = self._comprehend(node, [node.key, node.value], add)
        return self.meter.made(made) if missing is None else self._lost(missing, (made,))

    def _comprehend(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        made: Sequence[ast.expr],
        add: Callable[[], Missing | None],
    ) -> Missing | None:
        """Run ``add`` for every round. Returns why the whole result is missing, when it is."""
        later, scope = self._later, self._scope
        self._later = later or self._reaches([node])
        try:
            first = self.value_of(node.generators[0].iter)  # belongs to the scope around the comprehension
            self._scope = Scope(scope)
            self._scopes.append(self._scope)
            return self._go_through(node, 0, first, made, add)
        finally:
            self._scope = scope
            self._later = later

    def _go_through(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        level: int,
        value: Value,
        made: Sequence[ast.expr],
        add: Callable[[], Missing | None],
    ) -> Missing | None:
        generator, inner = node.generators[level], node.generators[level + 1 :]
        if type(value) is Missing:
            self._skip_for_good([generator.target, *generator.ifs, *inner, *made], value)
            return value
        items = items_of(self, value)
        unknown: Missing | None = None
        for position, item in enumerate(items):
            self.meter.charge()
            self._rounds.append(position)
            tick = self._ticks + 1
            try:
                self._bind(generator.target, item)
                passed = self._passes(generator.ifs, [*inner, *made])
                if type(passed) is Missing:
                    unknown = unknown or passed
                elif passed and inner:
                    value = self.value_of(inner[0].iter)
                    unknown = self._go_through(node, level + 1, value, made, add) or unknown
                elif passed:
                    unknown = add() or unknown
            except _UncertainSignal as signal:
                more_rounds = position + 1 < len(items) and self._reaches([node])
                if more_rounds or any(self._not_reached_since(part, tick) for part in [*generator.ifs, *inner, *made]):
                    raise _UndecidedError(signal.cause) from signal
                raise
            finally:
                self._rounds.pop()
        return unknown

    def _passes(self, conditions: Sequence[ast.expr], then: Sequence[ast.AST]) -> bool | Missing:
        for position, condition in enumerate(conditions):
            value = self.value_of(condition)
            if isinstance(value, Missing):
                self._skip_for_good([*conditions[position + 1 :], *then], value)
                return value
            if not value:
                return False
        return True

    # -------------------------------------------------------------- calls

    def _call(self, node: ast.Call) -> Value:
        reference = self._program.references.get(node.func)
        if reference is None:
            opened = chained_open(node, self._program.references)
            return self._call_value(node) if opened is None else self._use_file(node, opened)
        args, kwargs = self._arguments(node)
        match reference.kind:
            case NameKind.TOOL:
                names = self._host.parameters(reference.name)
                return self._outside(node, reference.name, dict(zip(names, args, strict=False)) | kwargs)
            case NameKind.SCHEDULE:
                return self._outside(node, reference.name, dict(zip(SCHEDULE_PARAMETERS, args, strict=False)) | kwargs)
            case NameKind.PRINT:
                return self._print(node, args, kwargs)
            case NameKind.ASK:
                return self._end(node, args[0], more=reference.name == MORE)
            case NameKind.LIBRARY if isinstance(function := LIBRARY[reference.name], Function):
                return self._run_library(function, args, kwargs)
        raise TypeError("this is not a function")

    def _arguments(self, node: ast.Call) -> tuple[list[Value], dict[str, Value]]:
        args = [self.value_of(arg) for arg in node.args]
        return args, {keyword.arg: self.value_of(keyword.value) for keyword in node.keywords if keyword.arg}

    def _call_value(self, node: ast.Call) -> Value:
        """Call a method, or a function that is a value of the script."""
        if isinstance(node.func, ast.Attribute):
            value = self.value_of(node.func.value)
            args, kwargs = self._arguments(node)
            value = settled(value)  # working out the arguments may have changed it
            if type(value) is Missing:
                holder, name = self._holder(node.func.value, value), node.func.attr
                if type(holder) is Missing and name in CHANGING_METHODS:
                    self._change_hidden(
                        value, [kind for kind, methods in METHODS.items() if name in methods] or [OpenFile]
                    )
                return self._lost(value, (holder, *args, *kwargs.values()), kwargs.get(KEY_PARAMETER))
            return self._call_method(value, node.func.attr, args, kwargs)
        function = self.value_of(node.func)
        args, kwargs = self._arguments(node)
        if isinstance(function, ScriptFunction):
            return self._call_function(function, args, kwargs, node)
        if isinstance(function, Function):
            return self._run_library(function, args, kwargs)
        if type(function) is not Missing:
            raise TypeError("this is not a function")
        if any(path[len(self._path)] == self._program.spans[node][0] for path in self._here):
            raise _UndecidedError(function)
        self._hide(*args, *kwargs.values())
        self._change_everything(function)
        exits = self._regions.of([node]).exits
        if exits:
            raise _UncertainSignal(exits, function)
        return function

    def _call_method(self, value: Value, name: str, args: list[Value], kwargs: dict[str, Value]) -> Value:
        if isinstance(value, OpenFile):
            return self._file_method(value, name, args, kwargs)
        method = METHODS.get(type(value), {}).get(name)
        if method is None or (type(value) is Record and name in value):
            raise script_error(f"`{name}` is not a method of this kind of value")
        return self._run_method(method, value, args, kwargs)

    def _run_method(self, method: Function, value: Value, args: list[Value], kwargs: dict[str, Value]) -> Value:
        result = run_method(self, method, value, args, kwargs)
        if type(result) is not Missing:
            return result
        return self._lost(result, (value, *args, *kwargs.values()), kwargs.get(KEY_PARAMETER))

    def _run_library(self, function: Function, args: list[Value], kwargs: dict[str, Value]) -> Value:
        result = run_function(self, function, args, kwargs)
        if type(result) is not Missing:
            return result
        called = [kwargs.get(KEY_PARAMETER), *(args[:1] if function.name in TAKE_A_FUNCTION else ())]
        return self._lost(result, (*args, *kwargs.values()), *called)

    def call(self, function: Value, args: list[Value]) -> Value:
        """Call a function a library function was given."""
        if type(function) is Missing:
            self._hide(*args)
            self._change_everything(function)
            return function
        if isinstance(function, ScriptFunction):
            return settled(self._call_function(function, args, {}, None))
        if isinstance(function, Function):
            return settled(self._run_library(function, args, {}))
        raise TypeError("this is not a function")

    def _call_function(
        self, function: ScriptFunction, args: list[Value], kwargs: Mapping[str, Value], node: ast.Call | None
    ) -> Value:
        if self._functions_open >= self.meter.limits.max_call_depth:
            raise limit_error("too many functions inside each other")
        scope = Scope(function.scope, function.own)
        self._scopes.append(scope)
        for name, value in _bound(function, args, kwargs).items():
            scope.set(name, value)
        number = _CALLBACK if node is None else self._program.spans[node][0]
        level = len(self._path)
        start, end = self._program.spans[self._statement]
        before = self._scope, self._path, self._here, self._later, self._statement
        self._later = self._later or any(start <= path[level] < end and path[level] != number for path in self._here)
        self._here = [path for path in self._here if path[level] == number]
        self._path = (*self._path, number)
        self._scope = scope
        self._functions_open += 1
        try:
            if isinstance(function.node, ast.Lambda):
                return self.value_of(function.node.body)
            self._run_block(function.node.body)
            return None
        except _ReturnSignal as signal:
            return signal.value
        except _UncertainSignal as signal:
            if Exit.RETURN not in signal.exits or len(signal.exits) > 1:
                signal.exits.discard(Exit.RETURN)
                raise
            return signal.cause
        finally:
            self._functions_open -= 1
            self._scope, self._path, self._here, self._later, self._statement = before

    # -------------------------------------------------------------- what reaches outside

    def _outside(self, node: ast.Call, tool: str, given: Mapping[str, Value]) -> Value:
        """A tool call: note it when it is the wanted one, and give the result the host has for it."""
        place = (*self._path, self._program.spans[node][0])
        key = CallKey(site=self._program.sites[place].id, round=tuple(self._rounds))
        arguments: dict[str, Any] = {}  # Any: JSON values, checked by the model below
        missing: dict[str, Missing] = {}
        for name, value in given.items():
            reason = self.meter.walk(value)
            if reason is None:
                arguments[name] = give_out(value, self.meter)
            else:
                missing[name] = reason
        self._reach(place)
        if place in self._wanted:
            self.runs.append(PreparedCall(key=key, tool=tool, line=node.lineno, arguments=arguments, missing=missing))
        if missing:
            return missing_in(missing.values())
        result = self._host.result(key, ToolCall(tool=tool, arguments=arguments, line=node.lineno))
        return result if type(result) is Missing else take_in(result, self.meter, self.clock.zone)

    def _print(self, node: ast.Call, args: list[Value], options: Mapping[str, Value]) -> Value:
        self._reach((*self._path, self._program.spans[node][0]))
        missing = self._missing_inside(*args, *options.values())
        if not self._printing:
            return missing
        if missing is not None:
            self.not_printed.append(missing)
            return missing
        separator, end = (default if options.get(name) is None else options[name] for name, default in _PRINT_DEFAULTS)
        if type(separator) is not str or type(end) is not str:
            raise TypeError("sep and end have to be text")
        self._note_data(*args)
        parts = [str(arg) for arg in args]
        size = sum(map(len, parts)) + len(separator) * len(parts) + len(end)
        self.meter.chars(size + sum(map(len, self.printed)))
        self.printed.append(self.meter.made(separator.join(parts) + end))
        return None

    def _note_data(self, *values: Value) -> None:
        """A list or record that becomes text, in ``print(rows)`` or ``f"{rows}"``, reads like code."""
        self.printed_data |= any(isinstance(value, dict | list | set | tuple) for value in values)

    def _end(self, node: ast.Call, text: Value, *, more: bool) -> Value:
        """The script ends here: the user is asked, or the model looks at the results."""
        self._reach((*self._path, self._program.spans[node][0]))
        if self._printing:
            missing = self._missing_inside(text)
            if more:  # the text is a note to the model itself, so a gap in it is no loss
                self.more = "" if missing is not None else self.meter.made(str(text))
            elif missing is not None:
                self.not_printed.append(missing)
            else:
                self.question = self.meter.made(str(text))
        raise _FinishedSignal

    # -------------------------------------------------------------- files on a device

    def _open(self, node: ast.Call) -> tuple[Value, Value]:
        """The path, and the open file (or why there is none)."""
        args, options = self._arguments(node)
        path = (dict(zip(OPEN_PARAMETERS, args, strict=False)) | options)[OPEN_PARAMETERS[0]]
        mode = open_mode(node)
        if mode is None:
            raise ValueError("unknown mode")
        if mode != READ_MODE:
            return path, OpenFile(mode)
        text = self._outside(
            node, self._program.references[node.func].name, dict(zip(OPEN_PARAMETERS, (path, mode), strict=True))
        )
        if type(text) is Missing:
            return path, self._used(text)
        if type(text) is not str:
            raise script_error("the file is not text")
        return path, OpenFile(mode, text)

    def _close(self, node: ast.Call, path: Value, opened: OpenFile) -> Value:
        """Write the file: one call with everything the script wrote to it."""
        opened.closed = True
        content = opened.text if opened.unknown is None else opened.unknown
        given = dict(zip((*OPEN_PARAMETERS, CONTENT), (path, opened.mode, content), strict=True))
        result = self._outside(node, self._program.references[node.func].name, given)
        return result if type(result) is Missing else None

    def _use_file(self, node: ast.Call, opened: ast.Call) -> Value:
        """``<device>.open(path).read()`` and ``<device>.open(path, "w").write(text)``."""
        path, file = self._open(opened)
        args, kwargs = self._arguments(node)
        if type(file) is Missing:
            return file
        name = node.func.attr if isinstance(node.func, ast.Attribute) else ""
        result = self._file_method(file, name, args, kwargs)
        return result if name != WRITE_METHOD else self._close(opened, path, file)

    def _file_method(self, file: OpenFile, name: str, args: list[Value], kwargs: Mapping[str, Value]) -> Value:
        if file.closed:
            raise script_error("the file is closed: use it inside `with`")
        if kwargs or len(args) != (name == WRITE_METHOD):
            raise TypeError("another number of arguments")
        if (name == WRITE_METHOD) is (file.mode == READ_MODE):
            raise script_error("the file is open for the other direction")
        if name != WRITE_METHOD:
            text, file.text = file.text, ""  # like Python: what was read is behind us
            return self.meter.made(text if name == "read" else ScriptList(io.StringIO(text, newline="\n").readlines()))
        text = args[0]
        if type(text) is Missing:
            file.unknown = text
            return text
        if type(text) is not str:
            raise TypeError("write() takes text")
        self.meter.chars(len(file.text) + len(text))
        file.text = self.meter.made(file.text + text)
        return len(text)


_PRINT_DEFAULTS = (("sep", " "), ("end", "\n"))
_CONVERSIONS: dict[int, Callable[[Value], str]] = {ord("s"): str, ord("r"): repr, ord("a"): ascii}
#: What ``<operator>=`` changes itself instead of making a new value.
_CHANGED_IN_PLACE: dict[type[ast.operator], tuple[type, ...]] = {
    ast.Add: (ScriptList,),
    ast.Mult: (ScriptList,),
    ast.BitOr: (ScriptDict, Record, ScriptSet),
    ast.BitAnd: (ScriptSet,),
    ast.BitXor: (ScriptSet,),
    ast.Sub: (ScriptSet,),
}
#: Statements whose blocks check by themselves what was left open in them.
_WITH_BLOCKS = (ast.If, ast.For, ast.Try, ast.With)

# One handler per node and no default (PAI-ORCH-043, L1). Any: each handler takes its own node type.
_STATEMENTS: dict[type[ast.stmt], Callable[[_Interpreter, Any], None]] = {
    ast.Expr: _Interpreter._run_expression,
    ast.Assign: _Interpreter._run_assign,
    ast.AnnAssign: _Interpreter._run_annotated,
    ast.AugAssign: _Interpreter._run_augmented,
    ast.If: _Interpreter._run_if,
    ast.For: _Interpreter._run_for,
    ast.Break: _Interpreter._run_break,
    ast.Continue: _Interpreter._run_continue,
    ast.Pass: _Interpreter._run_pass,
    ast.Import: _Interpreter._run_pass,
    ast.ImportFrom: _Interpreter._run_pass,
    ast.FunctionDef: _Interpreter._run_function,
    ast.Return: _Interpreter._run_return,
    ast.Try: _Interpreter._run_try,
    ast.With: _Interpreter._run_with,
}
_EXPRESSIONS: dict[type[ast.expr], Callable[[_Interpreter, Any], Value]] = {
    ast.Constant: _Interpreter._constant,
    ast.Name: _Interpreter._name,
    ast.Attribute: _Interpreter._attribute,
    ast.Subscript: _Interpreter._subscript,
    ast.BinOp: _Interpreter._binary,
    ast.UnaryOp: _Interpreter._unary,
    ast.BoolOp: _Interpreter._bool,
    ast.Compare: _Interpreter._compare,
    ast.IfExp: _Interpreter._if_expression,
    ast.JoinedStr: _Interpreter._joined,
    ast.FormattedValue: _Interpreter._formatted,
    ast.List: _Interpreter._list,
    ast.Tuple: _Interpreter._tuple,
    ast.Set: _Interpreter._set,
    ast.Dict: _Interpreter._dict,
    ast.Lambda: _Interpreter._lambda,
    ast.ListComp: _Interpreter._list_comprehension,
    ast.GeneratorExp: _Interpreter._list_comprehension,
    ast.SetComp: _Interpreter._set_comprehension,
    ast.DictComp: _Interpreter._dict_comprehension,
    ast.Call: _Interpreter._call,
}


def _body_of(function: ScriptFunction) -> Sequence[ast.AST]:
    return [function.node.body] if isinstance(function.node, ast.Lambda) else function.node.body


def _bound(function: ScriptFunction, args: list[Value], kwargs: Mapping[str, Value]) -> dict[str, Value]:
    """The parameters of a call by name."""
    arguments = function.node.args
    positional = [arg.arg for arg in (*arguments.posonlyargs, *arguments.args)]
    names = [*positional, *(arg.arg for arg in arguments.kwonlyargs)]
    given = dict(zip(positional, args, strict=False))
    if len(args) > len(positional) or given.keys() & kwargs.keys() or not set(names).issuperset(kwargs):
        raise TypeError("the arguments do not fit the function")
    bound = {**function.defaults, **given, **kwargs}
    if len(bound) != len(names):
        raise TypeError("an argument is not given")
    return bound

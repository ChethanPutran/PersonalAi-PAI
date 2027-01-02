"""Checks the text of a script: every mistake at once, each with its line and what to write instead."""

from __future__ import annotations

import ast
import dataclasses
import re
from collections.abc import Iterable, Iterator, Sequence

from pai.planning.script.dates import date_format_problem
from pai.planning.script.errors import ScriptErrorCode, ScriptRunError
from pai.planning.script.language import (
    ALLOWED_NODES,
    ENDS,
    METHOD_HINTS,
    MODULES,
    MORE,
    NAME_HINTS,
    NOT_AVAILABLE,
    OPEN,
    OPEN_IGNORED_OPTIONS,
    OPEN_PARAMETERS,
    PARAMETER_HINTS,
    PRINT,
    PRINT_OPTIONS,
    READ_METHODS,
    READ_MODE,
    REFUSED_NODES,
    RESERVED_NAMES,
    SCHEDULE_PARAMETERS,
    SCHEDULES,
    TOOL_ERROR,
    WRITE_METHOD,
    full_name,
)
from pai.planning.script.library import KEY_PARAMETER, LIBRARY, METHODS
from pai.planning.script.models import ScriptIssue, ScriptLimits, ToolNames
from pai.planning.script.program import (
    EFFECTS,
    NameKind,
    Program,
    Reference,
    SiteFinder,
    is_open,
    number_nodes,
    open_mode,
    own_nodes,
)

#: Mistakes reported together. More than this and the model is better off writing the script again.
MAX_ISSUES = 20

#: What a plain sentence does not have. Broken code must never be shown to the user as if it were the answer.
_LOOKS_LIKE_CODE = re.compile(
    r"=|\(\S|[\x00-\x08]|^\s*(?:@|(?:def|if|elif|else|for|while|import|from|try|except|with|return|class|print)\b)",
    re.MULTILINE,
)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_KNOWN_METHODS = frozenset(name for table in METHODS.values() for name in table) | READ_METHODS | {WRITE_METHOD}
#: Methods of a value that people hand to ``key=`` without calling them.
_METHODS_AS_KEY = frozenset({"get", "count", "index"})
_CALL_FIRST = "call it on a line before, keep the result in a variable and use that"


def parse_script(
    text: str,
    names: ToolNames,
    limits: ScriptLimits | None = None,
    *,
    first_call: int = 1,
    given: Sequence[str] = (),
) -> Program | list[ScriptIssue]:
    """Check a script.

    Args:
        text: What the model wrote.
        names: Which names are tools, devices and folders.
        limits: Bounds of the script; the defaults when left out.
        first_call: Number of its first call. A script that goes on after another one counts on, so that no two steps
            of a request have the same id.
        given: The earlier results its first calls stand for (``given.py``). These calls are never made.

    Returns:
        The program, or every mistake found.
    """
    bounds = limits or ScriptLimits()
    try:
        tree = _parse(text, bounds)
        program = _Checker(text, tree, names, bounds, first_call).program()
        stand_ins = (site.id for site in program.calls)
        return dataclasses.replace(program, given=dict(zip(stand_ins, given, strict=False))) if given else program
    except ScriptRunError as err:
        return [ScriptIssue(code=err.code, line=max(err.line, 1), text=err.text, hint=err.hint)]
    except _IssuesFoundError as err:
        return err.issues


class _IssuesFoundError(Exception):
    def __init__(self, issues: list[ScriptIssue]) -> None:
        super().__init__(f"{len(issues)} mistakes")
        self.issues = issues


def _parse(text: str, limits: ScriptLimits) -> ast.Module:
    if len(text) > limits.max_text_chars:
        raise ScriptRunError(
            ScriptErrorCode.TOO_LONG, f"the script is longer than {limits.max_text_chars} characters", hint="shorten it"
        )
    try:
        tree = ast.parse(text)
    except SyntaxError as err:
        if text.strip() and not _LOOKS_LIKE_CODE.search(text):
            return ast.parse(f"{PRINT}({text.strip()!r})")  # a plain sentence is the answer itself
        raise ScriptRunError(ScriptErrorCode.SYNTAX, f"not valid Python: {err.msg}", line=err.lineno or 1) from err
    except (RecursionError, MemoryError, ValueError) as err:  # too deep for the parser, or text that is not Unicode
        raise ScriptRunError(ScriptErrorCode.SYNTAX, "Python cannot read this script", hint="write it simpler") from err
    if not any(not isinstance(node, ast.Pass) for node in tree.body):
        raise ScriptRunError(
            ScriptErrorCode.EMPTY,
            "the script does nothing",
            hint="write the whole script, or say with print why it cannot be done",
        )
    _check_size(tree, limits)
    _spell_out_keys(tree)
    return tree


def _spell_out_keys(tree: ast.Module) -> None:
    """``max(sizes, key=sizes.get)`` is read as ``key=lambda entry: sizes.get(entry)``: a method is no value here."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.keyword) and node.arg == KEY_PARAMETER and isinstance(node.value, ast.Attribute)):
            continue
        method = node.value
        if method.attr in _METHODS_AS_KEY:
            used = {part.id for part in ast.walk(method) if isinstance(part, ast.Name)}
            name = next(one for one in ("entry", "one_entry") if one not in used or one == "one_entry")
            call = ast.Call(func=method, args=[ast.Name(id=name, ctx=ast.Load())], keywords=[])
            arguments = ast.arguments(posonlyargs=[], args=[ast.arg(arg=name)], kwonlyargs=[], kw_defaults=[], defaults=[])
            node.value = ast.copy_location(ast.Lambda(args=arguments, body=call), method)
            ast.fix_missing_locations(node.value)


def _check_size(tree: ast.Module, limits: ScriptLimits) -> None:
    count = 0
    open_nodes: list[tuple[ast.AST, int]] = [(tree, 0)]
    while open_nodes:
        node, depth = open_nodes.pop()
        count += 1
        if count > limits.max_nodes or depth > limits.max_nesting:
            raise ScriptRunError(
                ScriptErrorCode.TOO_LONG, "the script is too long or nested too deeply", hint="write it simpler"
            )
        open_nodes.extend((child, depth + 1) for child in ast.iter_child_nodes(node))


class _Checker:
    """One check of one script."""

    def __init__(
        self, text: str, tree: ast.Module, names: ToolNames, limits: ScriptLimits, first_call: int
    ) -> None:
        self._text = text
        self._tree = tree
        self._names = names
        self._limits = limits
        self._first_call = first_call
        self._issues: list[ScriptIssue] = []
        self._nodes = list(_without_annotations(tree))
        self._parents = {child: node for node in self._nodes for child in ast.iter_child_nodes(node)}
        self._functions: dict[str, list[ast.FunctionDef]] = {}
        for node in self._nodes:
            if isinstance(node, ast.FunctionDef):
                self._functions.setdefault(node.name, []).append(node)
        self._variables = self._assigned_names()
        self._imported: dict[str, str] = {}
        self._references: dict[ast.AST, Reference] = {}

    def program(self) -> Program:
        """The checked program. Raises ``_IssuesFoundError`` with everything that is wrong."""
        self._check_syntax()
        self._stop_on_issues()
        self._check_imports()
        self._check_assignments()
        self._resolve_names()
        self._stop_on_issues()
        outside, asking = self._functions_that_reach_outside()
        self._check_calls()
        self._check_places_of_effects(outside)
        self._check_recursion()
        self._stop_on_issues()
        spans = number_nodes(self._tree)
        functions = {name: self._functions[name][0] for name in outside}
        finder = SiteFinder(self._references, spans, functions, self._limits, self._first_call)
        finder.visit(self._tree)
        return Program(
            text=self._text,
            limits=self._limits,
            tree=self._tree,
            references=self._references,
            spans=spans,
            calls=tuple(finder.calls.values()),
            sites=finder.calls,
            outputs=frozenset(finder.outputs),
            asking=asking,
            first_call=self._first_call,
        )

    def _issue(self, node: ast.AST, text: str, hint: str = "") -> None:
        issue = ScriptIssue(code=ScriptErrorCode.NOT_ALLOWED, line=getattr(node, "lineno", 1), text=text, hint=hint)
        if issue not in self._issues:
            self._issues.append(issue)

    def _stop_on_issues(self) -> None:
        if self._issues:
            raise _IssuesFoundError(sorted(self._issues, key=lambda issue: issue.line)[:MAX_ISSUES])

    # -------------------------------------------------------------- syntax

    def _check_syntax(self) -> None:
        for node in self._nodes:
            if isinstance(node, ast.operator | ast.unaryop | ast.cmpop):
                continue  # Python shares one object between all uses, so it has no place: checked with its parent
            self._check_kind(node, node)
            if isinstance(node, ast.BinOp | ast.UnaryOp | ast.AugAssign):
                self._check_kind(node.op, node)
            if type(node) in ALLOWED_NODES:
                self._check_node(node)
            # Annotations are never worked out. Python would run a call in one, so a script must not seem to have it.
            if any(isinstance(part, ast.Call) for found in _annotations(node) for part in ast.walk(found)):
                self._issue(node, "a type annotation cannot call anything", "leave it out")

    def _check_kind(self, node: ast.AST, place: ast.AST) -> None:
        kind = type(node)
        if kind in ALLOWED_NODES:
            return
        name, hint = REFUSED_NODES.get(kind, (kind.__name__, ""))
        self._issue(self._with_line(place), f"`{name}` {NOT_AVAILABLE}", hint)

    def _with_line(self, node: ast.AST) -> ast.AST:
        while not hasattr(node, "lineno") and node in self._parents:
            node = self._parents[node]
        return node

    def _check_node(self, node: ast.AST) -> None:
        for name in _names_in(node):
            if name.startswith("_") and name != "_":  # `for _ in range(3)`
                self._issue(self._with_line(node), f"the name `{name}` {NOT_AVAILABLE}", "a name cannot start with _")
        match node:
            case ast.Constant():
                self._check_constant(node)
            case ast.BinOp(op=ast.Mod(), left=ast.JoinedStr() | ast.Constant(value=str())):
                self._issue(node, f"% on a text {NOT_AVAILABLE}", 'use an f-string: f"{value}"')
            case ast.Compare():
                self._check_comparison(node)
            case ast.Starred():
                self._check_star(node)
            case ast.Return() if self._around(node, (ast.FunctionDef,)) is None:
                self._issue(node, "`return` outside a function", "use `if` / `else`, or put the code in a function")
            case ast.Break() | ast.Continue() if self._loop_around(node) is None:
                self._issue(node, "`break` and `continue` only work in a loop")
            case ast.FunctionDef():
                self._check_function(node)
            case ast.arguments(vararg=None, kwarg=None):
                names = [arg.arg for arg in (*node.posonlyargs, *node.args, *node.kwonlyargs)]
                if len(names) != len(set(names)):
                    self._issue(self._with_line(node), "two parameters have the same name")
            case ast.arguments():
                self._issue(self._with_line(node), f"*args and **kwargs {NOT_AVAILABLE}", "name every parameter")
            case ast.keyword(arg=None):
                self._issue(node, f"** in a call {NOT_AVAILABLE}", "write every argument")
            case ast.Dict() if None in node.keys:
                self._issue(node, f"** in a dict {NOT_AVAILABLE}", "use a | b")
            case ast.ExceptHandler():
                if not (isinstance(node.type, ast.Name) and node.type.id == TOOL_ERROR):
                    self._issue(
                        node,
                        "only `except ToolError` is available",
                        "test a value before you use it; `except ToolError` is for a tool that failed",
                    )
            case ast.comprehension(is_async=1):
                self._issue(self._with_line(node), f"`async` {NOT_AVAILABLE}")
            case ast.FormattedValue(format_spec=ast.JoinedStr(values=[ast.Constant(value=str() as spec)])):
                problem = date_format_problem(spec) if "%" in spec[:-1] else None
                if problem:
                    self._issue(node, problem)
            case ast.Attribute() | ast.Subscript() if isinstance(node.ctx, ast.Store):
                if isinstance(node, ast.Attribute):
                    self._issue(node, "a field cannot be assigned with a dot", 'use value["name"] = ...')
                elif isinstance(node.slice, ast.Slice):
                    self._issue(node, "a slice cannot be assigned", "build a new list")

    def _check_constant(self, node: ast.Constant) -> None:
        if node.value is not None and type(node.value) not in (str, int, float, bool):
            self._issue(node, f"{type(node.value).__name__} {NOT_AVAILABLE}", "use text or a number")
        elif isinstance(node.value, int) and node.value.bit_length() > self._limits.max_int_bits:
            self._issue(node, "a number is too large")

    def _check_comparison(self, node: ast.Compare) -> None:
        sides = [node.left, *node.comparators]
        for operator, left, right in zip(node.ops, sides, sides[1:], strict=False):
            if isinstance(operator, ast.Is | ast.IsNot) and not (_is_singleton(left) or _is_singleton(right)):
                self._issue(node, "`is` only compares with None, True or False", "use ==")

    def _check_star(self, node: ast.Starred) -> None:
        parent = self._parents.get(node)
        if not isinstance(node.ctx, ast.Store):
            self._issue(node, f"* in a call or a list {NOT_AVAILABLE}", 'use a + b, or "\\n".join(lines)')
        elif not isinstance(parent, ast.Tuple | ast.List) or sum(isinstance(e, ast.Starred) for e in parent.elts) > 1:
            self._issue(node, "only one *rest is possible on the left side")

    def _check_function(self, node: ast.FunctionDef) -> None:
        if node.type_params:
            self._issue(node, f"type parameters {NOT_AVAILABLE}", "leave them out")
        for decorator in node.decorator_list:
            called = decorator.func if isinstance(decorator, ast.Call) else None
            if not (isinstance(called, ast.Name) and called.id in SCHEDULES):
                self._issue(node, "only @at(...) and @every(...) can stand above a function")
        if len(node.decorator_list) > 1:
            self._issue(node, "a function can have one schedule only", "write a second function")

    def _around(self, node: ast.AST, kinds: tuple[type[ast.AST], ...]) -> ast.AST | None:
        current = self._parents.get(node)
        while current is not None and not isinstance(current, kinds):
            current = self._parents.get(current)
        return current

    def _loop_around(self, node: ast.AST) -> ast.For | None:
        child, current = node, self._parents.get(node)
        while current is not None and not isinstance(current, ast.FunctionDef):
            if isinstance(current, ast.For) and child not in current.orelse:
                return current
            child, current = current, self._parents.get(current)
        return None

    # -------------------------------------------------------------- names

    def _assigned_names(self) -> dict[str, ast.AST]:
        """Every name the script gives a value, in any scope, and where it does so first."""
        names: dict[str, ast.AST] = {}
        for node in self._nodes:
            match node:
                case ast.Name(ctx=ast.Store()):
                    names.setdefault(node.id, node)
                case ast.arg():
                    names.setdefault(node.arg, node)
                case ast.FunctionDef():
                    names.setdefault(node.name, node)
                case ast.ExceptHandler(name=str()):
                    names.setdefault(str(node.name), node)
        return names

    def _check_imports(self) -> None:
        for node in self._nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self._import(node, alias.name, alias.asname or alias.name.split(".")[0], alias.asname is not None)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    whole = f"{node.module or ''}.{alias.name}"
                    target = whole if self._is_known(whole) else alias.name
                    self._import(node, target, alias.asname or alias.name, True)

    def _import(self, node: ast.stmt, target: str, name: str, renamed: bool) -> None:
        """An import of something that is there only gives it a name. Nothing is ever loaded."""
        if not self._is_known(target):
            root = target.split(".")[0]
            self._issue(
                node,
                f"`{target}` cannot be imported",
                NAME_HINTS.get(target, NAME_HINTS.get(root, "everything there is can be used without an import")),
            )
        elif name in self._variables:
            self._issue(node, f"`{name}` is imported and also used as a variable", "give the variable another name")
        elif renamed and full_name(target) != full_name(name):
            if name in RESERVED_NAMES or self._imported.get(name, target) != target:
                self._issue(node, f"`{name}` already means something else", "import it under another name")
            self._imported[name] = target

    def _is_known(self, name: str) -> bool:
        return (
            name in MODULES
            or full_name(name) in LIBRARY
            or self._names.is_tool(name)
            or self._names.is_namespace(name)
            or name in RESERVED_NAMES
        )

    def _check_assignments(self) -> None:
        for name, node in self._variables.items():
            if (
                name in RESERVED_NAMES
                or self._names.is_tool(name)
                or (self._names.is_namespace(name) and not self._may_be_variable(name))
            ):
                use = f"use `my_{name}`"
                if self._names.is_namespace(name) and self._names.constant(name) is not None:
                    use = f"`{name}` is the device itself and can be used right away, so leave this line out; for anything else {use}"
                self._issue(node, f"`{name}` already means something else and cannot be a variable", use)

    def _may_be_variable(self, name: str) -> bool:
        """``location = phone.location.get()`` is fine, ``location = location.get()`` is not: Python would look for the
        method in the variable."""
        return self._names.may_be_variable(name) and not any(
            self._names.is_tool(dotted)
            for node in self._nodes
            if isinstance(node, ast.Attribute)
            and (dotted := dotted_name(node)) is not None
            and dotted.startswith(f"{name}.")
        )

    def _resolve_names(self) -> None:
        done: set[ast.AST] = set()
        for node in self._nodes:  # parents come first, so the longest dotted name wins
            if node in done or not isinstance(node, ast.Name | ast.Attribute):
                continue
            dotted = dotted_name(node)
            if dotted is None:
                continue
            root, _, rest = dotted.partition(".")
            if root in self._variables or (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)):
                continue
            whole = self._imported.get(root, root) + (f".{rest}" if rest else "")
            reference = self._reference(whole)
            if reference is not None:
                self._references[node] = reference
                done.update(_chain(node))
            elif isinstance(node, ast.Name):
                self._unknown_name(node)
            elif self._leads_to_names(node):
                hint = self._names.hint(whole) or NAME_HINTS.get(root, METHOD_HINTS.get(node.attr, ""))
                self._issue(node, f"there is no `{whole}`", hint)
                done.update(_chain(node))

    def _reference(self, name: str) -> Reference | None:
        if name == PRINT:
            return Reference(NameKind.PRINT, name)
        if name in ENDS:
            return Reference(NameKind.ASK, name)
        if name in SCHEDULES:
            return Reference(NameKind.SCHEDULE, name)
        if name.endswith(f".{OPEN}") and self._names.opens_files(name):
            return Reference(NameKind.OPEN, name)
        if self._names.is_tool(name):
            return Reference(NameKind.TOOL, name)
        known = full_name(name)
        if known in LIBRARY:
            return Reference(NameKind.LIBRARY, known)
        if self._names.constant(name) is not None:
            return Reference(NameKind.CONSTANT, name)
        return None

    def _leads_to_names(self, node: ast.Attribute) -> bool:
        """Whether what is left of the last dot holds names, so that a missing one is a mistake."""
        dotted = dotted_name(node.value)
        if dotted is None:
            return False
        root, _, rest = dotted.partition(".")
        whole = self._imported.get(root, root) + (f".{rest}" if rest else "")
        return whole in MODULES or full_name(whole) in LIBRARY or self._names.is_namespace(whole)

    def _unknown_name(self, node: ast.Name) -> None:
        if node.id == TOOL_ERROR:
            if not isinstance(self._parents.get(node), ast.ExceptHandler):
                self._issue(node, "`ToolError` only goes with `except`")
        elif self._names.is_namespace(node.id) or node.id in MODULES:
            hint = self._names.hint(node.id) or f"call one of its functions: {node.id}.name(...)"
            self._issue(node, f"`{node.id}` is not a value", hint)
        else:
            hint = self._names.hint(node.id) or NAME_HINTS.get(node.id, "give it a value first")
            self._issue(node, f"`{node.id}` does not exist", hint)

    # -------------------------------------------------------------- calls and effects

    def _check_calls(self) -> None:
        for node in self._nodes:
            reference = self._references.get(node)
            parent = self._parents.get(node)
            is_called = isinstance(parent, ast.Call) and parent.func is node
            if reference is not None and reference.kind in EFFECTS and not is_called:
                self._issue(node, f"`{reference.name}` has to be called where it is used", f"{reference.name}(...)")
            if isinstance(node, ast.Call):
                self._check_call(node, self._references.get(node.func))
            elif isinstance(node, ast.With):
                for item in node.items:
                    if not is_open(item.context_expr, self._references):
                        self._issue(node, "`with` only opens a file", 'with <device>.open(path, "w") as f:')

    def _check_call(self, node: ast.Call, reference: Reference | None) -> None:
        keywords = [keyword.arg for keyword in node.keywords]
        if len(keywords) != len(set(keywords)):
            self._issue(node, "an argument is given twice")
        if reference is None:
            if isinstance(node.func, ast.Attribute) and node.func.attr not in _KNOWN_METHODS:
                self._issue(
                    node,
                    f"there is no method `{node.func.attr}`",
                    METHOD_HINTS.get(node.func.attr) or self._names.hint(node.func.attr) or "see the tool list",
                )
            return
        match reference.kind:
            case NameKind.TOOL:
                self._check_arguments(node, self._names.parameters(reference.name), reference.name)
            case NameKind.SCHEDULE:
                self._check_arguments(node, SCHEDULE_PARAMETERS, reference.name)
                if not isinstance(self._parents.get(node), ast.FunctionDef):
                    self._issue(node, f"`{reference.name}` stands above a function", f"@{reference.name}(...)")
            case NameKind.OPEN:
                self._check_open(node, reference.name)
            case NameKind.PRINT:
                if not PRINT_OPTIONS.issuperset(keywords):
                    self._issue(node, "print only takes `sep` and `end`")
            case NameKind.ASK:
                if len(node.args) != 1 or keywords:
                    example = 'more("which log looks worst")' if reference.name == MORE else 'ask("Which folder?")'
                    self._issue(node, f"{reference.name} takes one text", example)
            case NameKind.LIBRARY if reference.name == "next":
                if not node.args or not isinstance(node.args[0], ast.GeneratorExp):
                    self._issue(node, "`next` only takes a generator", "next((x for x in items if ...), None)")

    def _check_arguments(self, node: ast.Call, parameters: tuple[str, ...], name: str) -> None:
        if len(node.args) > len(parameters):
            self._issue(node, f"`{name}` takes at most {len(parameters)} arguments without a name")
        for keyword in node.keywords:
            if keyword.arg and keyword.arg not in parameters:
                known = ", ".join(parameters) or "nothing"
                other = PARAMETER_HINTS.get(keyword.arg)
                hint = f"it takes: {known}" + (f"; {other}" if other else "")
                self._issue(node, f"`{name}` has no parameter `{keyword.arg}`", hint)
            if keyword.arg in parameters[: len(node.args)]:
                self._issue(node, f"`{name}` gets `{keyword.arg}` twice")

    def _check_open(self, node: ast.Call, name: str) -> None:
        mode = open_mode(node)
        if mode is None:
            self._issue(node, f'`{name}` opens a file with "r", "w" or "a"')
        options = {keyword.arg for keyword in node.keywords}
        if len(node.args) > len(OPEN_PARAMETERS) or not options.issubset({*OPEN_PARAMETERS, *OPEN_IGNORED_OPTIONS}):
            self._issue(node, f"`{name}` takes a path and a mode")
        if not node.args and OPEN_PARAMETERS[0] not in options:
            self._issue(node, f"`{name}` needs a path")
        parent = self._parents.get(node)
        if isinstance(parent, ast.withitem):
            return
        called = self._parents.get(parent) if isinstance(parent, ast.Attribute) else None
        usable = READ_METHODS if mode == READ_MODE else {WRITE_METHOD}
        if (
            not isinstance(parent, ast.Attribute)
            or parent.attr not in usable
            or not (isinstance(called, ast.Call) and called.func is parent)
        ):
            opened, use = (f'{name}(path, "{mode or "w"}")', f"{WRITE_METHOD}(text)")
            if mode == READ_MODE:
                opened, use = f"{name}(path)", "read()"
            hint = f"with {opened} as f:, or {opened}.{use}"
            app = f"{name.removesuffix(f'.{OPEN}')}.app.open"
            if mode == READ_MODE and self._names.is_tool(app):
                hint += f"; to show the file in an app, {app}(path)"
            self._issue(node, "a file is used where it is opened", hint)

    def _functions_that_reach_outside(self) -> tuple[set[str], frozenset[str]]:
        """Names of the functions that call a tool, print or ask, themselves or through another one."""
        outside: set[str] = set()
        asking: set[str] = set()
        calls: dict[str, set[str]] = {}
        for name, functions in self._functions.items():
            calls[name] = set()
            for node in own_nodes([child for function in functions for child in function.body]):
                reference = self._references.get(node)
                if reference is not None and reference.kind in EFFECTS:
                    outside.add(name)
                    if reference.kind is NameKind.ASK:
                        asking.add(name)
                elif isinstance(node, ast.Name) and node.id in self._functions:
                    calls[name].add(node.id)
        for found in (outside, asking):
            size = -1
            while size != len(found):
                size = len(found)
                found.update(name for name, called in calls.items() if called & found)
        scheduled = {name for name, functions in self._functions.items() if any(f.decorator_list for f in functions)}
        self._check_scheduled(scheduled)
        return outside - scheduled, frozenset(asking - scheduled)

    def _check_scheduled(self, scheduled: set[str]) -> None:
        for node in self._nodes:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in scheduled:
                self._issue(node, f"`{node.id}` runs at its time only", "write a second function for now")

    def _check_places_of_effects(self, outside: set[str]) -> None:
        for name in outside:
            if len(self._functions[name]) > 1 or self._is_assigned_elsewhere(name):
                self._issue(self._functions[name][-1], f"two things are called `{name}`", "give each its own name")
        for node in self._nodes:
            reference = self._references.get(node)
            if reference is not None and reference.kind in EFFECTS:
                name = reference.name
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in outside:
                name = node.id
                parent = self._parents.get(node)
                if not (isinstance(parent, ast.Call) and parent.func is node):
                    self._issue(node, f"`{name}` calls a tool, so it has to be called by its name", _CALL_FIRST)
                    continue
            else:
                continue
            place = self._forbidden_place(node)
            if place:
                self._issue(node, f"`{name}` cannot be called in {place}", _CALL_FIRST)

    def _is_assigned_elsewhere(self, name: str) -> bool:
        return any(
            (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == name)
            or (isinstance(node, ast.arg) and node.arg == name)
            or (isinstance(node, ast.ExceptHandler) and node.name == name)
            for node in self._nodes
        )

    def _forbidden_place(self, node: ast.AST) -> str:
        """Places whose calls Python makes an unknown number of times, or at another moment than it looks."""
        child, current = node, self._parents.get(node)
        while current is not None and not isinstance(current, ast.stmt):
            if isinstance(current, ast.Lambda):
                return "a lambda"
            if isinstance(current, ast.comprehension) and child in current.ifs:
                return "the condition of a comprehension"
            if isinstance(current, ast.arguments):
                return "a default value"
            child, current = current, self._parents.get(current)
        return ""

    def _check_recursion(self) -> None:
        for name, functions in self._functions.items():
            reached: set[str] = set()
            todo = {name}
            while todo:
                called = {
                    node.id
                    for function in todo
                    for definition in self._functions[function]
                    for node in own_nodes(list(definition.body))
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in self._functions
                }
                todo = called - reached
                reached |= called
            if name in reached:
                self._issue(functions[0], f"`{name}` calls itself", "use a loop")


def _annotations(node: ast.AST) -> Iterator[ast.AST]:
    return filter(None, (getattr(node, name, None) for name in ("annotation", "returns")))


def _without_annotations(tree: ast.Module) -> Iterator[ast.AST]:
    """Every node, parents first, without type annotations: they mean nothing to a script."""
    open_nodes: list[ast.AST] = [tree]
    while open_nodes:
        node = open_nodes.pop(0)
        yield node
        skipped = {id(annotation) for annotation in _annotations(node)}
        open_nodes.extend(child for child in ast.iter_child_nodes(node) if id(child) not in skipped)


def _names_in(node: ast.AST) -> Iterable[str]:
    match node:
        case ast.Name():
            return (node.id,)
        case ast.Attribute():
            return (node.attr,)
        case ast.arg():
            return (node.arg,)
        case ast.FunctionDef() | ast.ExceptHandler():
            return (node.name,) if node.name else ()
        case ast.keyword():
            return (node.arg,) if node.arg else ()
        case ast.alias():
            return (*node.name.split("."), *((node.asname,) if node.asname else ()))
        case ast.ImportFrom():
            return (node.module or "_").split(".")
    return ()


def _is_singleton(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and (node.value is None or isinstance(node.value, bool))


def dotted_name(node: ast.AST) -> str | None:
    """``server.docker.ps`` for the nodes that spell it, ``None`` for anything else."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join((node.id, *reversed(parts)))


def _chain(node: ast.expr) -> Iterator[ast.expr]:
    """The nodes inside a dotted name."""
    while isinstance(node, ast.Attribute):
        node = node.value
        yield node

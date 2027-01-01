"""Which value a name of a script can mean at each place where it stands.

Every assignment makes a new version of its variable: in ``text = server.cat(p)`` and then ``text = summarize(text)`` the
second line reads the first version and makes another. Where two ways meet (after an ``if``, at the start of each round of a
loop) there is a version that can be either. Functions, lambdas and comprehensions have variables of their own.

A version is a text like ``text:4``. No name of a script has a colon.
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterable, Iterator, Mapping

#: Name -> the version it has here.
_Here = dict[str, str]


class Variables:
    """The versions of all variables of one script."""

    def __init__(self, tree: ast.Module, functions: Collection[str]) -> None:
        """``functions`` of the script are no variables."""
        #: Version -> the earlier versions it may be.
        self.may_be: dict[str, set[str]] = {}
        self._functions = functions
        self._of: dict[ast.AST, str] = {}
        self._count = 0
        # A function reads a variable around it when it is called, and then it can have any version: "all of them".
        self._all: dict[str, str] = {}  # version -> the name for all versions of its variable
        self._read_late: set[str] = set()
        self._scope: dict[str, str] = {}  # variable of the function being read -> its name for all versions
        self._block(tree.body, {})
        for version, every in self._all.items():
            if every in self._read_late:
                self.may_be.setdefault(every, set()).add(version)

    def of(self, node: ast.Name | ast.arg | ast.ExceptHandler) -> str:
        """The version a name reads or makes."""
        return self._of.get(node) or _name_of(node)

    def written(self, target: ast.AST) -> set[str]:
        """The versions an assignment makes."""
        return {self.of(name) for name in _stored([target])}

    # -------------------------------------------------------------- versions

    def _make(self, name: str, *may_be: str) -> str:
        self._count += 1
        version = f"{name}:{self._count}"
        self._all[version] = self._scope.get(name, name)
        if may_be:
            self.may_be[version] = set(may_be)
        return version

    def _set(self, node: ast.Name | ast.arg | ast.ExceptHandler, here: _Here, *may_be: str) -> None:
        name = _name_of(node)
        if name and name not in self._functions:
            here[name] = self._of[node] = self._make(name, *may_be)

    def _set_all(self, target: ast.AST, here: _Here) -> None:
        """An assignment to ``target``. In ``rows[i] = x`` both names are only read."""
        self._read(target, here)
        for name in _stored([target]):
            self._set(name, here)

    def _meet(self, *ways: _Here) -> _Here:
        """After several ways of which one was taken."""
        met: _Here = {}
        for name in {name for way in ways for name in way}:
            versions = {way.get(name) or self._scope.get(name, name) for way in ways}
            met[name] = versions.pop() if len(versions) == 1 else self._make(name, *versions)
        return met

    def _either(self, here: _Here, nodes: Iterable[ast.AST]) -> _Here:
        """A new version of every variable that ``nodes`` set, before they were read."""
        after = dict(here)
        for name in {_name_of(node) for node in _stored(nodes, handlers=True)} - set(self._functions):
            after[name] = self._make(name, here.get(name) or self._scope.get(name, name))
        return after

    def _came_from(self, later: _Here, since: int) -> None:
        """Every version made since then can also be what ``later`` has."""
        made = [version for version in self._all if int(version.rpartition(":")[2]) > since]
        for name, version in later.items():
            every = self._all.get(version)
            found = {other for other in made if self._all[other] == every and other.startswith(f"{name}:")}
            if found and every is not None:
                self.may_be.setdefault(version, set()).update(found - {version})

    # -------------------------------------------------------------- statements

    def _block(self, statements: Iterable[ast.stmt], here: _Here) -> _Here:
        for statement in statements:
            here = self._statement(statement, here)
        return here

    def _statement(self, node: ast.stmt, here: _Here) -> _Here:
        here = dict(here)
        match node:
            case ast.Assign():
                self._read(node.value, here)
                for target in node.targets:
                    self._set_all(target, here)
            case ast.AnnAssign():
                if node.value is not None:
                    self._read(node.value, here)
                    self._set_all(node.target, here)
            case ast.AugAssign():
                self._read(node.value, here)
                if isinstance(node.target, ast.Name):
                    self._set(node.target, here, self._version(node.target.id, here))
                else:
                    self._read(node.target, here)
            case ast.If():
                self._read(node.test, here)
                return self._meet(self._block(node.body, here), self._block(node.orelse, here))
            case ast.For():
                return self._loop(node, here)
            case ast.Try():
                return self._try(node, here)
            case ast.With():
                for item in node.items:
                    self._read(item.context_expr, here)
                    if item.optional_vars is not None:
                        self._set_all(item.optional_vars, here)
                return self._block(node.body, here)
            case ast.FunctionDef():
                self._function(node, here)
            case _:
                self._read(node, here)
        return here

    def _loop(self, node: ast.For, here: _Here) -> _Here:
        self._read(node.iter, here)
        start = self._either(here, [node.target, *node.body])
        since = self._count
        inside = dict(start)
        self._set_all(node.target, inside)
        self._block(node.body, inside)
        self._came_from(start, since)  # the next round, and what comes after the loop
        return self._meet(start, self._block(node.orelse, start))

    def _try(self, node: ast.Try, here: _Here) -> _Here:
        failed = self._either(here, node.body)
        whole = self._either(here, [*node.body, *node.handlers, *node.orelse])
        since = self._count
        ways = [self._block(node.body, here)]
        self._came_from(failed, since)
        ways[0] = self._block(node.orelse, ways[0])
        for handler in node.handlers:
            inside = dict(failed)
            if handler.name:
                self._set(handler, inside)
            ways.append(self._block(handler.body, inside))
        if not node.finalbody:
            return self._meet(*ways)
        self._came_from(whole, since)  # `finally` runs wherever the rest ended
        return self._block(node.finalbody, whole)

    def _function(self, node: ast.FunctionDef | ast.Lambda, here: _Here) -> None:
        """A function of its own. Variables from around it have whatever version they have when it is called."""
        for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
            self._read(default, here)
        parameters = [part for part in ast.iter_child_nodes(node.args) if isinstance(part, ast.arg)]
        body: list[ast.AST] = [node.body] if isinstance(node, ast.Lambda) else [*node.body]
        outer = self._scope
        self._count += 1
        own = {_name_of(part) for part in (*parameters, *_stored(body, handlers=True))}
        self._scope = outer | {name: f"{name}:all{self._count}" for name in own}
        inside: _Here = {}
        for parameter in parameters:
            self._set(parameter, inside)
        if isinstance(node, ast.Lambda):
            self._read(node.body, inside)
        else:
            for decorator in node.decorator_list:
                self._read(decorator, here)
            self._block(node.body, inside)
        self._scope = outer

    # -------------------------------------------------------------- expressions

    def _version(self, name: str, here: Mapping[str, str]) -> str:
        if name in here:
            return here[name]
        every = self._scope.get(name, name)
        self._read_late.add(every)
        return every

    def _read(self, node: ast.AST, here: _Here) -> None:
        """Note the version of every name that is read in ``node``."""
        match node:
            case ast.Name(ctx=ast.Load()):
                self._of[node] = self._version(node.id, here)
            case ast.Lambda():
                self._function(node, here)
            case ast.ListComp() | ast.SetComp() | ast.GeneratorExp() | ast.DictComp():
                inside = dict(here)
                for part in node.generators:
                    self._read(part.iter, inside)
                    self._set_all(part.target, inside)
                    for condition in part.ifs:
                        self._read(condition, inside)
                for made in (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,):
                    self._read(made, inside)
            case _:
                for child in ast.iter_child_nodes(node):
                    self._read(child, here)


def _name_of(node: ast.AST) -> str:
    if isinstance(node, ast.ExceptHandler):
        return node.name or ""
    return node.id if isinstance(node, ast.Name) else node.arg if isinstance(node, ast.arg) else ""


def _stored(nodes: Iterable[ast.AST], *, handlers: bool = False) -> Iterator[ast.Name | ast.ExceptHandler]:
    """Every name that ``nodes`` set, without those of a function or comprehension inside."""
    todo = list(nodes)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            yield node
        if handlers and isinstance(node, ast.ExceptHandler) and node.name:
            yield node
        if not isinstance(
            node, ast.FunctionDef | ast.Lambda | ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp
        ):
            todo.extend(ast.iter_child_nodes(node))

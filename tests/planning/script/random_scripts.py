"""Random scripts with tool calls, and real Python to run them with. Seeded, so a failure can be repeated.

Every tool is a pure function of its arguments, so Python and the interpreter get the same results whatever the order.
"""

from __future__ import annotations

import contextlib
import io
import random
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from pai.planning.script.models import Missing, MissingReason, ToolCall
from tests.planning.script.kit import Host

NUMBERS = ("a", "b", "c")
LISTS = ("xs", "ys")
TOOLS = {
    "server.num": ("x",),
    "server.items": ("x",),
    "server.act": ("x",),
    "server.fails": ("x",),
    "server.open": ("path", "mode"),
}


class ToolError(Exception):
    """What a failed tool raises in the Python run."""


def answer(tool: str, x: Any) -> Any:
    """The result of a tool, ``ToolError`` when it fails."""
    size = sum(map(ord, repr(x)))
    if tool == "server.fails" and size % 2:
        raise ToolError("failed")
    if tool == "server.items":
        return [size % 7, size % 5, size % 3][: size % 4]
    return size % 11


@dataclass
class Writer:
    """Writes one random script."""

    rng: random.Random
    lines: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    budget: int = 26
    tools: bool = True

    def script(self) -> str:
        """The text of the script."""
        self.lines += ["a = 1", "b = 2", "c = 3", "xs = [1, 2]", "ys = xs" if self.rng.random() < 0.5 else "ys = [3]"]
        self.lines += [
            "def adder(items):",
            "    return lambda v: items.append(v)",
            "add_x, add_y = adder(xs), adder(ys)",
        ]
        self.lines += ["rows = [xs, ys]", "d = {'k': ys, 'n': 1}", "pick = lambda row: row"]
        for number in range(self.rng.randint(0, 2)):
            self._function(f"f{number}")
        self._block(0, loop=False, function=False, size=self.rng.randint(3, 8))
        self.lines.append("print(a, b, c, xs, ys, rows, d)")
        return "\n".join(self.lines)

    def _add(self, depth: int, text: str) -> None:
        self.lines.append("    " * depth + text)

    def _function(self, name: str) -> None:
        self._add(0, f"def {name}(p, zs):")
        self._block(1, loop=False, function=True, size=self.rng.randint(1, 4))
        if self.rng.random() < 0.7:
            self._add(1, f"return {self._number()}")
        self.functions.append(name)

    def _number(self, deep: int = 0) -> str:
        pick = self.rng.random()
        name = self.rng.choice(NUMBERS)
        if deep > 2 or pick < 0.3:
            return name
        if pick < 0.4:
            return str(self.rng.randint(0, 5))
        if pick < 0.55:
            return f"({self._number(deep + 1)} {self.rng.choice('+-*')} {self._number(deep + 1)})"
        if pick < 0.65:
            return f"{self.rng.choice(('len', 'sum'))}({self._list(deep + 1)})"
        if pick < 0.72:
            return f"({self._number(deep + 1)} if {self._condition(deep + 1)} else {self._number(deep + 1)})"
        if pick < 0.9 and self.tools:
            return f"server.num({self._number(deep + 1)})"
        if self.functions and pick < 0.97:
            return f"({self.rng.choice(self.functions)}({self._number(deep + 1)}, {self.rng.choice(LISTS)}) or 0)"
        return f"max([{self._number(deep + 1)}, 1])"

    def _list(self, deep: int = 0) -> str:
        pick = self.rng.random()
        name = self.rng.choice(LISTS)
        if deep > 2 or pick < 0.4:
            return name
        if pick < 0.55:
            return f"[{self._number(deep + 1)}, {self._number(deep + 1)}]"
        if pick < 0.7 and self.tools:
            return f"server.items({self._number(deep + 1)})"
        if pick < 0.85:
            condition = f" if v > {self.rng.randint(0, 3)}" if self.rng.random() < 0.5 else ""
            inside = "server.num(v)" if self.tools and self.rng.random() < 0.4 else "v + a"
            return f"[{inside} for v in {self._list(deep + 1)}{condition}]"
        return f"sorted({name}, key=lambda v: -v)"

    def _change(self, function: bool) -> str:
        """A statement that changes a list or dict, often through another name."""
        value = self._local(function)
        ways = [
            f"rows[{self.rng.randint(0, 1)}].append({value})",
            f"d['k'].append({value})",
            f"d['n'] += {value}",
            f"d['n'] = {value}",
            f"d.setdefault('k', xs).append({value})",
            f"pick(xs).append({value})",
            f"xs[0] = {value}",
            f"xs[0], b_ = {value}, 1",
            f"rows[0] += [{value}]",
            f"[ys.append(v) for v in [{value}]]",
            f"d.update(n={value})",
            f"(xs if {self._condition(1)} else ys).append({value})",
            f"rows[{self._number(1)} % 2].append({value})",
            f"ys = xs if {self._condition(1)} else ys",
            f"rows.append(xs if {self._condition(1)} else ys)",
            f"[row for row in rows if {self._number(2)}] and rows[-1].append({value})",
            f"sorted([{value}], key=lambda v: ys.append(v) or v)",
            f"list(map(lambda v: xs.append(v), {self._list(1)}[:2]))",
            f"pick(rows[{self._number(1)} % 2]).append({value})",
            f"(pick if {self._condition(1)} else (lambda row: ys))(xs).append({value})",
            f"pick = pick if {self._condition(1)} else (lambda row: ys)",
            f"xs.sort(key=lambda v: {self._number(1)} - v)",
            f"rows.sort(key=lambda row: row.append({value}) or len(row))",
            f"add_x({value})",
            f"add_y({value})",
            f"(add_x if {self._condition(1)} else add_y)({value})",
            f"d['k'] = rows[{self._number(1)} % 2]",
            f"d[{self._number(1)} % 2] = xs",
            f"(d.get({self._number(1)} % 2) or ys).append({value})",
        ]
        return self.rng.choice([*ways, f"zs.append({value})", "zs += [1]", "zs = xs"] if function else ways)

    def _condition(self, deep: int = 0) -> str:
        pick = self.rng.random()
        if pick < 0.6 or deep > 1:
            return f"{self._number(deep + 1)} {self.rng.choice(('<', '>', '==', '!='))} {self._number(deep + 1)}"
        if pick < 0.8:
            return f"{self._condition(deep + 1)} {self.rng.choice(('and', 'or'))} {self._condition(deep + 1)}"
        return self.rng.choice((f"not {self.rng.choice(LISTS)}", f"{self._number(2)} in {self.rng.choice(LISTS)}"))

    def _block(self, depth: int, *, loop: bool, function: bool, size: int) -> None:
        for _ in range(size):
            self._statement(depth, loop=loop, function=function)
        self._add(depth, "pass")

    def _statement(self, depth: int, *, loop: bool, function: bool) -> None:
        self.budget -= 1
        pick = self.rng.random()
        small = self.rng.randint(1, 3)
        if self.budget < 0 or depth > 3:
            self._add(depth, f"{self.rng.choice(NUMBERS[1:])} = {self._local(function)}")
        elif pick < 0.2:
            self._add(depth, f"{self._own(function)} = {self._local(function)}")
        elif pick < 0.28:
            self._add(depth, f"{self.rng.choice(LISTS)}.append({self._local(function)})")
        elif pick < 0.32 and not function:
            self._add(depth, f"{self.rng.choice(LISTS)} = {self._list()}")
        elif pick < 0.36 and not function:
            self._add(depth, f"{self.rng.choice(LISTS)} += {self._list(2)}")
        elif pick < 0.42:
            self._add(depth, self._change(function))
        elif pick < 0.43:
            name = self.rng.choice(("row", "other"))
            self._add(depth, f"for {name} in rows:")
            self._add(depth + 1, f"{name}.append({self._local(function)})")
        elif pick < 0.45 and self.tools:
            self._add(depth, 'with server.open("p", "w") as file:')
            self._add(depth + 1, f"file.write(str({self._local(function)}))")
            self._block(depth + 1, loop=loop, function=function, size=1)
            self._add(depth + 1, 'file.write("end")')
        elif pick < 0.49 and self.tools:
            self._add(depth, f"server.act({self._local(function)})")
        elif pick < 0.52:
            self._add(depth, f"print({self._local(function)}, {self.rng.choice(LISTS)})")
        elif pick < 0.68:
            self._add(depth, f"if {self._condition()}:")
            self._block(depth + 1, loop=loop, function=function, size=small)
            if self.rng.random() < 0.5:
                self._add(depth, "else:")
                self._block(depth + 1, loop=loop, function=function, size=small)
        elif pick < 0.8:
            self._add(depth, f"for {self.rng.choice(('b', 'c'))} in {self._list()}[:3]:")
            self._block(depth + 1, loop=True, function=function, size=small)
            if self.rng.random() < 0.2:
                self._add(depth, "else:")
                self._block(depth + 1, loop=loop, function=function, size=1)
        elif pick < 0.88 and self.tools:
            self._add(depth, "try:")
            self._add(depth + 1, f"{self._own(function)} = server.fails({self._local(function)})")
            self._block(depth + 1, loop=loop, function=function, size=self.rng.randint(0, 2))
            self._add(depth, "except ToolError as e:")
            self._block(depth + 1, loop=loop, function=function, size=self.rng.randint(0, 2))
            if self.rng.random() < 0.3:
                # A `return` in `finally` would hide ordinary errors in Python; a script stops at them.
                last = self.rng.random() < 0.5
                self._add(depth, "finally:" if last else "else:")
                self._block(depth + 1, loop=loop and not last, function=function and not last, size=1)
        elif loop and pick < 0.94:
            self._add(depth, self.rng.choice(("break", "continue")))
        elif function:
            self._add(depth, f"return {self._local(function)}")
        else:
            self._add(depth, f"{self.rng.choice(LISTS)}.append({self._number()})")

    def _own(self, function: bool) -> str:
        return "p" if function else self.rng.choice(NUMBERS)

    def _local(self, function: bool) -> str:
        text = self._number()
        return f"({text} + p + len(zs))" if function and self.rng.random() < 0.5 else text


def random_script(seed: int, *, tools: bool = True) -> str:
    """The script number ``seed``."""
    return Writer(random.Random(seed), tools=tools).script()


@dataclass
class PythonRun:
    """What real Python did with a script."""

    text: str
    calls: list[tuple[str, Any]]
    error: BaseException | None


def run_in_python(script: str) -> PythonRun:
    """Run a generated script with Python itself."""
    made: list[tuple[str, Any]] = []

    class File:
        def __init__(self, _path: str, _mode: str) -> None:
            self.text = ""
            self.closed = False

        def __enter__(self) -> File:
            return self

        def write(self, text: str) -> int:
            if self.closed:
                raise ValueError("closed")
            self.text += text
            return len(text)

        def __exit__(self, kind: type[BaseException] | None, *_rest: object) -> None:
            self.closed = True
            if kind is None:  # PAI writes no half-finished file
                made.append(("server.open", self.text))

    def tool(name: str) -> Any:
        def call(x: Any) -> Any:
            made.append((name, x))
            return answer(name, x)

        return call

    server = SimpleNamespace(**{name.split(".")[1]: tool(name) for name in TOOLS})
    server.open = File
    captured = io.StringIO()
    error: BaseException | None = None
    with contextlib.redirect_stdout(captured):
        try:
            exec(script, {"server": server, "ToolError": ToolError})
        except Exception as err:
            error = err
    return PythonRun(text=captured.getvalue(), calls=made, error=error)


class RandomHost(Host):
    """Gives the results of the generated scripts for the calls that are ``known``."""

    def __init__(self, known: Any = lambda _key: True) -> None:
        super().__init__(tools=TOOLS, known=known)

    def result(self, key: Any, call: ToolCall) -> Any:
        if not self.known(key):
            return Missing(reason=MissingReason.PENDING, source=key)
        try:
            return None if call.tool == "server.open" else answer(call.tool, call.arguments["x"])
        except ToolError as err:
            return Missing(reason=MissingReason.FAILED, source=key, message=str(err))

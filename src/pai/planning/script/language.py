"""The syntax a script may use, and what to say about the rest (PAI-ORCH-043, section 4).

Everything that is not on the lists here or in ``library`` is refused. The interpreter has one handler per node type of
``ALLOWED_NODES`` and no default, so a forgotten case is an error and never a hole.
"""

from __future__ import annotations

import ast

from pai.planning.script.library import FREE_NAMES, LIBRARY, SAME_NAME
from pai.planning.script.operators import ARITHMETIC_OPERATORS, COMPARISONS, UNARY_OPERATORS

PRINT = "print"
ASK = "ask"
MORE = "more"
#: The device the request came from; replaced by its name before the script is checked (`this_device.py`).
THIS_DEVICE = "this_device"
#: Calls that end the script with a text: a question to the user, or what the model wants to look at before it goes on.
ENDS = (ASK, MORE)
TOOL_ERROR = "ToolError"
#: A schedule is a call too: its arguments are the time. The parameter names are those of ``@at(when, tz=...)``.
SCHEDULES = ("at", "every")
#: Changes when a script of an older version could mean something else. A stored script of another version is not resumed.
LANGUAGE_VERSION = 1
SCHEDULE_PARAMETERS = ("when", "tz")
PRINT_OPTIONS = frozenset({"sep", "end"})

OPEN = "open"
OPEN_PARAMETERS = ("path", "mode")
#: Accepted and not passed on: PAI reads and writes UTF-8.
OPEN_IGNORED_OPTIONS = frozenset({"encoding", "errors", "newline"})
#: Modes of ``<device>.open``, as the tool gets them.
OPEN_MODES = {"r": "r", "rt": "r", "w": "w", "wt": "w", "a": "a", "at": "a"}
READ_MODE = "r"
READ_METHODS = frozenset({"read", "readlines"})
WRITE_METHOD = "write"

MODULES = frozenset({"datetime", "json", "math", "re", "zoneinfo", "pytz"})
#: Names that always mean the same; a script cannot use them for its own variables. ``more`` is not one: it is a likely
#: name for a list, and the variable then wins.
RESERVED_NAMES = (
    frozenset(name.split(".")[0] for name in (*LIBRARY, *SAME_NAME)) | {PRINT, ASK, TOOL_ERROR, *SCHEDULES}
) - FREE_NAMES

ALLOWED_NODES: frozenset[type[ast.AST]] = frozenset(
    {
        ast.Module,
        ast.Expr,
        ast.Assign,
        ast.AugAssign,
        ast.AnnAssign,
        ast.If,
        ast.For,
        ast.Break,
        ast.Continue,
        ast.Pass,
        ast.FunctionDef,
        ast.Return,
        ast.Try,
        ast.ExceptHandler,
        ast.With,
        ast.withitem,
        ast.Import,
        ast.ImportFrom,
        ast.alias,
        ast.arguments,
        ast.arg,
        ast.keyword,
        ast.BoolOp,
        ast.And,
        ast.Or,
        ast.BinOp,
        *ARITHMETIC_OPERATORS,
        ast.UnaryOp,
        *UNARY_OPERATORS,
        ast.Lambda,
        ast.IfExp,
        ast.Dict,
        ast.Set,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
        ast.comprehension,
        ast.Compare,
        *COMPARISONS,
        ast.Call,
        ast.FormattedValue,
        ast.JoinedStr,
        ast.Constant,
        ast.Attribute,
        ast.Subscript,
        ast.Starred,
        ast.Name,
        ast.List,
        ast.Tuple,
        ast.Slice,
        ast.Load,
        ast.Store,
    }
)

#: What to write instead of a construct that is refused.
REFUSED_NODES: dict[type[ast.AST], tuple[str, str]] = {
    ast.While: ("while", "use `for _ in range(20):` with `break`"),
    ast.ClassDef: ("class", "use a dict"),
    ast.Global: ("global", "give the value to the function and return the new one"),
    ast.Nonlocal: ("nonlocal", "give the value to the function and return the new one"),
    ast.Delete: ("del", "build a new list, or use pop()"),
    ast.Raise: ("raise", 'say with print what is wrong, or use ask("...")'),
    ast.Assert: ("assert", "use `if`"),
    ast.Match: ("match", "use `if` / `elif`"),
    ast.AsyncFunctionDef: ("async", "write a plain function; PAI runs steps at the same time by itself"),
    ast.AsyncFor: ("async", "use a plain `for`"),
    ast.AsyncWith: ("async", "use a plain `with`"),
    ast.Await: ("await", "call it without await"),
    ast.Yield: ("yield", "collect the values in a list and return it"),
    ast.YieldFrom: ("yield", "collect the values in a list and return it"),
    ast.NamedExpr: (":=", "assign on a line of its own"),
    ast.TryStar: ("except*", "use `except ToolError`"),
    ast.LShift: ("<<", "multiply by a power of 2"),
    ast.RShift: (">>", "divide with //"),
    ast.Invert: ("~", "use `not`"),
    ast.MatMult: ("@", "use a loop"),
}
NOT_AVAILABLE = "this is not available"

#: Names models reach for, and what to write instead.
NAME_HINTS = {
    OPEN: 'write <device>.open("path"), for example server.open("/tmp/a.txt")',
    "input": 'use ask("...")',
    "exit": "let the script end, or use return in a function",
    "quit": "let the script end, or use return in a function",
    "sys": "let the script end, or use return in a function",
    "eval": "write the calculation itself",
    "exec": "write the code itself",
    "compile": "write the code itself",
    "getattr": 'use value["name"] or value.get("name")',
    "hasattr": 'use value.get("name")',
    "setattr": 'use value["name"] = ...',
    "type": "use isinstance(value, ...)",
    "Exception": "only `except ToolError` is available",
    "collections": "use a dict and .get(name, 0)",
    "Counter": "use a dict and .get(name, 0)",
    "defaultdict": "use a dict and .setdefault(name, [])",
    "os": 'use the tools of the device; paths are text: f"{folder}/{name}"',
    "pathlib": 'paths are text: f"{folder}/{name}"',
    "Path": 'paths are text: f"{folder}/{name}"',
    "time": "use datetime, or @at(...) for something that runs later",
    "subprocess": "use the tools of the device",
    "requests": "use the web tools",
    "iter": "use `for`",
    "frozenset": "use set",
}
METHOD_HINTS = {
    "close": "leave it out, a file closes by itself",
    "format": 'use an f-string: f"{value}"',
    "format_map": 'use an f-string: f"{value}"',
    "compile": "give the pattern to re.search, re.findall or re.sub",
    "timestamp": "compare the datetimes themselves",
    "isoweekday": "use weekday() + 1",
    "popitem": "use pop(name)",
    "fromkeys": "use {key: value for key in ...}",
    "symmetric_difference": "use a ^ b",
    "issubset": "use a <= b",
    "issuperset": "use a >= b",
}
#: A parameter that models give to a tool without it, and the tool that has it.
PARAMETER_HINTS = {
    "tail": "cat(path, tail=5) gives the last lines of a file",
    "head": "cat(path, head=5) gives the first lines of a file",
}


def full_name(name: str) -> str:
    """The name in ``LIBRARY`` for another way to write it: ``datetime.datetime.now`` is ``datetime.now``."""
    parts = name.split(".")
    for length in range(len(parts), 0, -1):
        known = SAME_NAME.get(".".join(parts[:length]))
        if known is not None:
            return ".".join((known, *parts[length:]))
    return name

"""Regular expressions of a script: Python's ``re`` rules, run by the ``regex`` package because it can stop on time.

Two things the time limit does not cover are checked before: ``regex`` unrolls ``{n}`` while it compiles (a short pattern
can ask for 10**14 copies, and compiling cannot be stopped), and it reads a few constructs differently from ``re``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import regex

from pai.planning.script.errors import limit_error, script_error
from pai.planning.script.values import Meter, ScriptDict, ScriptList, Value

#: Copies all ``{n}`` of one pattern may ask for together. Compiling this many takes a few milliseconds.
MAX_PATTERN_COPIES = 20_000
ALLOWED_FLAGS = re.IGNORECASE | re.MULTILINE | re.DOTALL

_QUANTIFIER = re.compile(r"\{(\d+)?(,)?(\d+)?\}")
_MAX_QUANTIFIER_DIGITS = 9
_NAMED_CHARACTER = re.compile(r"\\N\{[^}]*\}")
_GROUP_REFERENCE = re.compile(r"\\(?:g<|\d)")
_ESCAPED = re.compile(r"\\(.)", re.DOTALL)
_ESCAPES_IN_REPLACEMENT = "abfnrtvg"  # letters Python knows there; it refuses any other one


class ScriptMatch:
    """What ``re.search`` gives a script: the match without the objects behind it."""

    __slots__ = ("found",)

    def __init__(self, found: regex.Match[str]) -> None:
        self.found = found

    def __getitem__(self, group: int | str) -> Value:
        return self.found[group]

    def __repr__(self) -> str:
        return "<match>"


def search(meter: Meter, pattern: Value, string: Value, flags: Value = 0, *, how: str) -> Value:
    """``re.search``, ``re.match`` or ``re.fullmatch``, named by ``how``."""
    compiled = _compiled(meter, pattern, string, flags)
    try:
        found = getattr(compiled, how)(string, timeout=meter.limits.pattern_seconds)
    except TimeoutError as err:
        raise _too_slow() from err
    return None if found is None else ScriptMatch(found)


def find_matches(meter: Meter, pattern: Value, string: Value, flags: Value = 0) -> Value:
    """``re.finditer``, worked out at once."""
    return meter.made(ScriptList(ScriptMatch(found) for found in _all(meter, pattern, string, flags)))


def find_all(meter: Meter, pattern: Value, string: Value, flags: Value = 0) -> Value:
    """``re.findall``: the whole match, the only group, or a tuple of all groups."""
    found = ScriptList()
    for match in _all(meter, pattern, string, flags):
        groups = match.groups("")
        found.append(match.group() if not groups else groups[0] if len(groups) == 1 else groups)
        meter.entries(len(found) * max(1, len(groups)))
    return found


def split(meter: Meter, pattern: Value, string: Value, maxsplit: Value = 0, flags: Value = 0) -> Value:
    """``re.split``."""
    parts = ScriptList()
    end = 0
    for count, match in enumerate(_all(meter, pattern, string, flags)):
        if maxsplit and count >= maxsplit:
            break
        parts.extend((string[end : match.start()], *match.groups()))
        meter.entries(len(parts))
        end = match.end()
    parts.append(string[end:])
    return parts


def substitute(meter: Meter, pattern: Value, repl: Value, string: Value, count: Value = 0, flags: Value = 0) -> Value:
    """``re.sub`` with a text as replacement."""
    if type(repl) is not str:
        raise script_error("the replacement of re.sub has to be a string")
    escaped = {char for char in _ESCAPED.findall(repl) if char.isascii() and char.isalpha()}
    if not escaped.issubset(_ESCAPES_IN_REPLACEMENT):
        raise script_error("unknown escape in the replacement of re.sub")
    references = len(_GROUP_REFERENCE.findall(repl))
    parts: list[str] = []
    size = end = 0
    for number, match in enumerate(_all(meter, pattern, string, flags)):
        if count and number >= count:
            break
        longest = max((len(group) for group in (match.group(), *match.groups("")) if group), default=0)
        meter.chars(size + len(repl) + references * longest)  # before the replacement is made
        filled = _filled(match, repl) if "\\" in repl else repl
        parts.extend((string[end : match.start()], filled))
        size += match.start() - end + len(filled)
        meter.chars(size)
        end = match.end()
    return meter.made("".join((*parts, string[end:])))


def _filled(match: regex.Match[str], new: str) -> str:
    try:
        return str(match.expand(new))
    except (regex.error, IndexError) as err:
        raise script_error("the replacement of re.sub names a group that is not there") from err


def _all(meter: Meter, pattern: Value, text: Value, flags: Value) -> Iterator[regex.Match[str]]:
    compiled = _compiled(meter, pattern, text, flags)
    try:
        for match in compiled.finditer(text, timeout=meter.limits.pattern_seconds):
            meter.charge()
            yield match
    except TimeoutError as err:
        raise _too_slow() from err


def _too_slow() -> Exception:
    return limit_error("a regular expression takes too long")


def _compiled(meter: Meter, pattern: Value, text: Value, flags: Value) -> Any:  # Any: `regex` has no public type here
    if type(pattern) is not str or type(text) is not str:
        raise script_error("a regular expression works on text only")
    if isinstance(flags, bool) or not isinstance(flags, int) or flags & ~ALLOWED_FLAGS:
        raise script_error("only the flags re.I, re.M and re.S are available")
    if len(pattern) > meter.limits.max_pattern_chars:
        raise limit_error("a regular expression is too long")
    meter.made(text)
    prepared = _prepared(pattern)
    try:
        re.compile(pattern, flags)  # what Python refuses is refused, whatever `regex` can do with it
        return regex.compile(prepared, int(flags) | regex.VERSION0)
    except (re.error, regex.error, OverflowError) as err:
        raise script_error("that is not a valid regular expression") from err


def _prepared(pattern: str) -> str:
    """The pattern for ``regex``: literal ``{`` escaped (``a{e}`` means something else there), its size checked."""
    out: list[str] = []
    # One entry per open group: [copies of everything before the last item, copies of the last item].
    groups = [[0, 0]]
    position = 0
    while position < len(pattern):
        char = pattern[position]
        quantifier = _QUANTIFIER.match(pattern, position) if char == "{" else None
        if quantifier is not None and (quantifier[1] or quantifier[3]):
            groups[-1][1] *= _copies(quantifier)
            taken = quantifier.group()
        elif char in "*+?|":
            taken = char
        elif char == "(":
            groups.append([0, 0])
            taken = char
        elif char == ")" and len(groups) > 1:
            inside = sum(groups.pop())
            _next_item(groups[-1], max(1, inside))
            taken = char
        else:
            taken = _item(pattern, position)
            _next_item(groups[-1], 1)
        if sum(map(sum, groups)) > MAX_PATTERN_COPIES:
            raise limit_error("a regular expression repeats too much")
        out.append("\\{" if taken == "{" else taken)
        position += len(taken)
    return "".join(out)


def _next_item(group: list[int], copies: int) -> None:
    group[0] += group[1]
    group[1] = copies


def _copies(quantifier: re.Match[str]) -> int:
    if any(len(digits or "") > _MAX_QUANTIFIER_DIGITS for digits in (quantifier[1], quantifier[3])):
        raise limit_error("a regular expression repeats too much")
    return max(1, int(quantifier[1] or 0), int(quantifier[3] or 0))


def _item(pattern: str, start: int) -> str:
    """The escape, character class or character at ``start``."""
    if pattern[start] == "\\":
        named = _NAMED_CHARACTER.match(pattern, start)
        return named.group() if named else pattern[start : start + 2]
    if pattern[start] != "[":
        return pattern[start]
    end = start + 1
    if pattern[end : end + 1] == "^":
        end += 1
    if pattern[end : end + 1] == "]":  # a `]` right at the start stands for itself
        end += 1
    while end < len(pattern) and pattern[end] != "]":
        if pattern.startswith("[:", end):
            raise script_error("a [: :] class is not available in a regular expression")
        end += 2 if pattern[end] == "\\" else 1
    return pattern[start : end + 1]


def match_group(match: ScriptMatch, *groups: Value) -> Value:
    """``match.group(...)``."""
    return match.found.group(*groups)


def match_groups(match: ScriptMatch, default: Value = None) -> Value:
    """``match.groups(default)``."""
    return tuple(match.found.groups(default))


def match_groupdict(match: ScriptMatch, default: Value = None) -> Value:
    """``match.groupdict(default)``."""
    return ScriptDict(match.found.groupdict(default))


def match_start(match: ScriptMatch, group: Value = 0) -> Value:
    """``match.start(group)``."""
    return match.found.start(group)


def match_end(match: ScriptMatch, group: Value = 0) -> Value:
    """``match.end(group)``."""
    return match.found.end(group)


def match_span(match: ScriptMatch, group: Value = 0) -> Value:
    """``match.span(group)``."""
    return match.found.span(group)

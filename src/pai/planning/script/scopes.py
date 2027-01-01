"""Variables of a running script, with Python's rules for who sees what."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from pai.planning.script.errors import script_error
from pai.planning.script.program import FunctionNode
from pai.planning.script.values import Value


class Nothing:
    """The name has no value (``None`` is one)."""


class Scope:
    """The variables of the script, of one function call or of one comprehension."""

    __slots__ = ("_outer", "_own", "_values")

    def __init__(self, outer: Scope | None = None, own: frozenset[str] = frozenset()) -> None:
        """``own``: names that belong to this function even before they have a value."""
        self._outer = outer
        self._own = own
        self._values: dict[str, Value] = {}

    def find(self, name: str) -> Value:
        """The value of ``name``, or ``Nothing``."""
        scope: Scope | None = self
        while scope is not None:
            if name in scope._values:
                return scope._values[name]
            if name in scope._own:
                return Nothing
            scope = scope._outer
        return Nothing

    def get(self, name: str) -> Value:
        """The value of ``name``. Raises when it has none yet."""
        value = self.find(name)
        if value is Nothing:
            raise script_error(f"`{name}` has no value at this point")
        return value

    def set(self, name: str, value: Value) -> None:
        """Give ``name`` a value here."""
        self._values[name] = value

    def values(self) -> list[Value]:
        """The values of all names set here."""
        return list(self._values.values())

    def remove(self, name: str) -> None:
        """Take the value of ``name`` away, as Python does after ``except ... as name``."""
        self._values.pop(name, None)


@dataclass(frozen=True, slots=True, eq=False)
class ScriptFunction:
    """A function or a lambda of the script."""

    name: str
    node: FunctionNode
    scope: Scope
    own: frozenset[str]
    defaults: Mapping[str, Value] = field(default_factory=dict)

    def __repr__(self) -> str:
        return f"<function {self.name}>"

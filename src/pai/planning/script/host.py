"""What the interpreter is told about the tools of a plan and about the results that are there (PAI-ORCH-044)."""

from __future__ import annotations

from typing import Any

from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.models import CallKey, Missing, MissingReason, ToolCall


class CatalogueHost:
    """The names of a plan's catalogue, at a time when no call has a result yet."""

    def __init__(self, catalogue: ScriptCatalogue) -> None:
        """``catalogue`` is the one the script was written with."""
        self.catalogue = catalogue

    def is_tool(self, name: str) -> bool:
        """Whether ``name`` can be called."""
        return self.catalogue.is_tool(name)

    def is_namespace(self, name: str) -> bool:
        """Whether ``name`` is a device or a tool family."""
        return self.catalogue.is_namespace(name)

    def parameters(self, name: str) -> tuple[str, ...]:
        """The parameter names of a tool, in the order of positional arguments."""
        return self.catalogue.parameters(name)

    def constant(self, name: str) -> Any:  # Any: the value of a constant
        """A device or one of its folders."""
        return self.catalogue.constant(name)

    def may_be_variable(self, name: str) -> bool:
        """Whether a script may use the name of a tool family for itself."""
        return self.catalogue.may_be_variable(name)

    def hint(self, name: str) -> str:
        """What to write instead of a name that does not exist."""
        return self.catalogue.hint(name)

    def result(self, key: CallKey, _call: ToolCall) -> Any:  # Any: plain data or ``Missing``
        """Nothing has run yet."""
        return Missing(reason=MissingReason.PENDING, source=key)

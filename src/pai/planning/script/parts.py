"""Whether a step of a script got a part where it wanted everything (PAI-ORCH-047, step 4)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pai.planning.script.host import is_cut
from pai.planning.script.shell_names import ResultView

_LIMIT = "limit"
#: With one of these a step returns a part because the script asked for one.
_ASKS_FOR_A_PART = frozenset({_LIMIT, "head", "tail", "top"})


def wanted_a_part(parameters: Mapping[str, Any], view: ResultView) -> bool:  # Any: JSON values
    """Whether the call itself says how much it wants. The largest limit there is means everything."""
    asked = _ASKS_FOR_A_PART & parameters.keys()
    limit = parameters.get(_LIMIT)
    if asked == {_LIMIT} and view.largest_limit and isinstance(limit, int):
        return limit < view.largest_limit
    return bool(asked)


def got_a_part(parameters: Mapping[str, Any], view: ResultView, outputs: Iterable[Any]) -> bool:  # Any: results
    """Whether the tool stopped before the end without having been told to: a count of its result would be wrong."""
    return not wanted_a_part(parameters, view) and any(is_cut(view, output) for output in outputs)

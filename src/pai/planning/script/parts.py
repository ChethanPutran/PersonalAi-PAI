"""Whether a step of a script got a part where it wanted everything (PAI-ORCH-047, step 4)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pai.common.extent import size_words, words_of
from pai.planning.script.host import is_cut, read_of_file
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


def part_words(view: ResultView, outputs: Sequence[Any]) -> str:  # Any: results
    """What the results of a step that got a part hold, in numbers and fixed words only. Empty when all is there."""
    cut = [output for output in outputs if is_cut(view, output)]
    reads = [read for output in cut if (read := read_of_file(view, output)) is not None]
    if not reads or len(reads) < len(cut):
        return words_of(outputs, cut) if cut else ""
    how_much = f"{size_words(sum(read.returned for read in reads))} of {size_words(sum(read.whole for read in reads))}"
    return f"the first {how_much}" if len(outputs) == 1 else f"the start of {len(cut)} of {len(outputs)} files, {how_much}"

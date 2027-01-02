"""Whether a result is everything there is (PAI-ORCH-047, step 4).

A tool that returns a list or a text says so in one way: ``truncated``, and ``total`` when it knows how many there are in
all. The two fields come first in a result, so they are still there when a reader shortens it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

TRUNCATED = "truncated"
TOTAL = "total"
#: The other names a plugin has for the same: how many matches a search found, and whether it came to the end.
_TOTALS = (TOTAL, "total_matches")
_COMPLETE = "complete"
_REST_CUT_OFF = "the rest was cut off"
_KB = 1000

#: For the declared output of a tool that cannot tell how many there are.
MAY_BE_PART: dict[str, Any] = {  # Any: a JSON schema
    TRUNCATED: {"type": "boolean", "description": "true when there is, or may be, more than was returned"}
}
#: For the declared output of a tool that knows how many there are.
COUNTED: dict[str, Any] = {  # Any: a JSON schema
    TOTAL: {"type": "integer", "description": "how many there are in all, also when fewer were returned"},
    **MAY_BE_PART,
}


class Extent(BaseModel):
    """How much of everything a result holds that is not everything."""

    model_config = ConfigDict(frozen=True)

    returned: int | None = Field(default=None, description="Items in the result; none for a text")
    total: int | None = Field(default=None, description="Items there are; none when the tool cannot tell")

    def words(self) -> str:
        """For the reply, made of numbers only."""
        if self.returned is not None and self.total is not None and self.total > self.returned:
            return f"{self.returned} of {self.total}"
        if self.returned is not None:
            return f"{self.returned}, and there may be more"
        if self.total is not None:
            return f"a part of {self.total}"
        return _REST_CUT_OFF


def counted(returned: int, total: int) -> dict[str, int | bool]:
    """The fields of a result whose tool knows how many there are."""
    return {TOTAL: total, TRUNCATED: total > returned}


def full_page(returned: int, asked: int) -> dict[str, bool]:
    """The field of a result whose tool cannot tell: as many as were asked for means there may be more."""
    return {TRUNCATED: returned >= asked}


def part_of(output: Any) -> Extent | None:  # Any: what a capability returned
    """How much ``output`` holds when it says that it is not everything, else ``None``."""
    if not isinstance(output, Mapping):
        return None
    if output.get(TRUNCATED) is not True and output.get(_COMPLETE) is not False:
        return None
    longest = max((len(value) for value in output.values() if isinstance(value, list)), default=0)
    total = next((n for name in _TOTALS if type(n := output.get(name)) is int), None)
    return Extent(returned=longest or None, total=total)


def words_of(outputs: Sequence[Any], cut: Sequence[Any]) -> str:  # Any: what a capability returned
    """How much the results of one step hold, for the reply. ``cut``: those of ``outputs`` that are not everything."""
    if len(outputs) > 1:
        return f"cut off in {len(cut)} of {len(outputs)} results"
    extent = part_of(cut[0]) if cut else None
    return extent.words() if extent is not None else _REST_CUT_OFF


def size_words(size: int) -> str:
    """``250 KB``, ``12.4 MB``."""
    if size < _KB:
        return f"{size} bytes"
    number, unit = (size / _KB, "KB") if size < _KB**2 else (size / _KB**2, "MB") if size < _KB**3 else (size / _KB**3, "GB")
    return f"{number:.1f}".removesuffix(".0") + f" {unit}"

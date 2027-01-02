"""One way to say that a result is not everything, and one way to read it (PAI-ORCH-047, step 4)."""

from __future__ import annotations

from typing import Any

import pytest

from pai.common.extent import Extent, counted, full_page, part_of


@pytest.mark.parametrize(
    ("output", "words"),
    [
        ({"truncated": True, "total": 134, "notes": [1] * 20}, "20 of 134"),
        ({"truncated": True, "results": [1] * 5}, "5, and there may be more"),
        ({"truncated": True, "text": "abc"}, "the rest was cut off"),
        ({"truncated": True, "total_matches": 500, "text": "a\nb"}, "a part of 500"),
        ({"complete": False, "groups": [1, 2], "labels": ["x"]}, "2, and there may be more"),
        ({"truncated": True, "total": True, "items": [1]}, "1, and there may be more"),
        ({"truncated": True, "total": 1, "items": [1]}, "1, and there may be more"),
    ],
)
def test_a_part_is_told_in_numbers(output: dict[str, Any], words: str) -> None:
    extent = part_of(output)
    assert extent is not None and extent.words() == words


@pytest.mark.parametrize(
    "output",
    [{"truncated": False, "total": 3}, {"items": [1]}, {"truncated": "yes"}, {"complete": True}, "text", [1], None],
)
def test_what_does_not_say_so_is_not_a_part(output: Any) -> None:
    assert part_of(output) is None


def test_the_fields_a_tool_returns() -> None:
    assert counted(20, 134) == {"total": 134, "truncated": True}
    assert counted(3, 3) == {"total": 3, "truncated": False} and counted(0, 0)["truncated"] is False
    assert full_page(5, 5) == {"truncated": True} and full_page(4, 5) == {"truncated": False}
    assert part_of({**counted(2, 9), "items": [1, 2]}) == Extent(returned=2, total=9)

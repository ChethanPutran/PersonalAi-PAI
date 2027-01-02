"""Small changes to the text of a script at places of its syntax tree. Lines stay where they are."""

from __future__ import annotations

import ast
from collections.abc import Iterable


def replaced(text: str, new: Iterable[tuple[ast.expr | ast.keyword, str]]) -> str:
    """The script with other words in the place of these expressions or ``name=value``. One over several lines stays as it is."""
    return _changed(
        text,
        [
            (node.lineno, node.col_offset, node.end_col_offset, words)
            for node, words in new
            if node.end_lineno == node.lineno and node.end_col_offset is not None
        ],
    )


def added_behind(text: str, new: Iterable[tuple[ast.expr, str]]) -> str:
    """The script with words right behind these expressions."""
    return _changed(
        text,
        [
            (node.end_lineno, node.end_col_offset, node.end_col_offset, words)
            for node, words in new
            if node.end_lineno is not None and node.end_col_offset is not None
        ],
    )


def _changed(text: str, places: Iterable[tuple[int, int, int, str]]) -> str:
    """``places``: line, first column, column behind the last one, and the new words. The last place is changed first."""
    lines = [line.encode() for line in text.split("\n")]  # the tree counts columns in bytes
    for number, start, end, words in sorted(places, reverse=True):
        line = lines[number - 1]
        lines[number - 1] = line[:start] + words.encode() + line[end:]
    return "\n".join(line.decode() for line in lines)

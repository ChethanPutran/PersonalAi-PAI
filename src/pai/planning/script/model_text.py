"""The text a script gives to a model: never more than one call reads, and honest about what was left out (PAI-ORCH-047).

A text longer than a value between two steps may be used to stop the script. A model reads only the beginning of it
anyway, so the beginning is what it gets, and ``is_part`` tells the tool that there was more. The tool says so in its
result, and a script cannot pass a summary of the beginning off as one of the whole.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue

from pai.llm.text_budget import MAX_TEXT_CHARS

#: The tools that read a text with a model -> the parameter with the text.
READ_BY_MODEL: Mapping[str, str] = {"text.summarize": "text"}
IS_PART = "is_part"


def readable(capability: str, values: dict[str, JsonValue], *, from_part: bool) -> dict[str, JsonValue]:
    """``values`` with the text cut to what a model reads at most.

    ``from_part``: the text comes from a result that was itself cut."""
    name = READ_BY_MODEL.get(capability)
    text = values.get(name) if name is not None else None
    if name is None or not isinstance(text, str):
        return values
    is_part = from_part or len(text) > MAX_TEXT_CHARS
    return {**values, name: text[:MAX_TEXT_CHARS], **({IS_PART: True} if is_part else {})}

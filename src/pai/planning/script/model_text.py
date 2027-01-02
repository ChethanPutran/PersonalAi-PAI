"""The text a script gives to a model: never more than a step may hand on, and honest about what was left out (PAI-ORCH-047).

A longer text used to stop the script. Now its beginning goes on, and ``is_part`` tells the tool that there was more. The
tool says so in its result, and a script cannot pass a summary of the beginning off as one of the whole.
"""

from __future__ import annotations

from pydantic import JsonValue

from pai.planning.large_values import MAX_KEPT_BYTES, READ_BY_MODEL

IS_PART = "is_part"


def readable(capability: str, values: dict[str, JsonValue], *, from_part: bool) -> dict[str, JsonValue]:
    """``values`` with the text cut to what a step may hand on.

    ``from_part``: the text comes from a result that was itself cut."""
    name = READ_BY_MODEL.get(capability)
    text = values.get(name) if name is not None else None
    if name is None or not isinstance(text, str):
        return values
    first = text.encode("utf-8", "replace")[:MAX_KEPT_BYTES].decode("utf-8", "ignore")
    is_part = from_part or len(first) < len(text)
    return {**values, name: first, **({IS_PART: True} if is_part else {})}

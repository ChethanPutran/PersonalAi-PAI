"""The JSON Schema of the planner's answer, for constrained decoding.

The planning prompt asks for a JSON array of tasks. With a server that supports constrained decoding (the `local`
provider, vLLM) and ``orchestrator.constrain_capability_ids`` on, ``capability`` can only be one of the ids the planner
was shown, so an invented id cannot be produced. Every other key is left open: the code checks it, with a message the
model can act on.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pai.planning.tool_search import FIND_TOOLS


def capability_enum_schema(capability_ids: Iterable[str], *, may_ask: bool = False) -> dict[str, Any]:
    """An array of task objects whose ``capability`` is one of ``capability_ids``.

    ``may_ask``: or the object that asks for tools which were not shown (``tool_search``)."""
    plan = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "name": {"type": "string"},
                "capability": {"type": "string", "enum": sorted(set(capability_ids))},
                "parameters": {"type": "object"},
                "depends_on": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["id", "capability"],
        },
        "minItems": 1,
    }
    if not may_ask:
        return plan
    ask = {"type": "object", "properties": {FIND_TOOLS: {"type": "string"}}, "required": [FIND_TOOLS]}
    return {"anyOf": [plan, ask]}

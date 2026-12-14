"""The JSON Schema of the planner's answer, for constrained decoding (``orchestrator.constrain_capability_ids``).

The planning prompt asks for a JSON array of tasks. A model sometimes invents a capability id on a long plan
(``maps.find``). With a server that supports constrained decoding the ``capability`` field is limited to the ids the
planner was shown, so an invented id cannot be produced at all. Only ``capability`` is constrained: every other key is
left open, because the planner adds optional ones (``device``, ``milestone`` ...) and the parser validates them anyway.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def capability_enum_schema(capability_ids: Iterable[str]) -> dict[str, Any]:
    """An array of task objects whose ``capability`` is one of ``capability_ids``."""
    return {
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

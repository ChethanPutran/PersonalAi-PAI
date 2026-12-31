"""The fields inside an object parameter of a plan step (``process`` of ``watch.create``: ``{"cmdline_contains": ...}``).

The planner was shown only "process: object", and the plan check stopped at the first level: a plan with made-up field
names (``command``, ``done``) was accepted and refused by the capability when it ran (ISS-0517). Pure: no model, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def has_fields(spec: Mapping[str, Any]) -> bool:
    """Whether a parameter is an object, or a list of objects, whose fields are declared."""
    items = spec.get("items")
    return bool(spec.get("properties") or (isinstance(items, Mapping) and items.get("properties")))


def unknown_field_problem(params: Mapping[str, Any], schema: Mapping[str, Any]) -> str | None:
    """What is wrong with the first object parameter holding a field its schema does not know, or None.

    Only for an object declared closed (``additionalProperties: false``): elsewhere the capability may accept more than
    it lists."""
    declared = schema.get("properties") or {}
    for name, value in params.items():
        spec = declared.get(name)
        if not isinstance(spec, Mapping) or not isinstance(value, Mapping):
            continue
        fields = spec.get("properties")
        if not fields or spec.get("additionalProperties") is not False:
            continue
        unknown = [str(key) for key in value if key not in fields]
        if unknown:
            return f"{name!r} has no field {', '.join(map(repr, unknown))}. Its fields: {', '.join(fields)}"
    return None

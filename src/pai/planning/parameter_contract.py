"""The parameters the planner is shown for a capability id that several plugins offer (PAI-ORCH-034 section 4.7).

Several plugins can offer one capability id (``files.read`` on a laptop, a phone and a server) and each manifest declares
its own parameters. The planner writes ONE plan for the id, and the router may send it to any of them, so showing it the
first plugin's parameters (what the router did before) lets a plan written with the laptop's names reach the phone.

``contract_parameters`` merges the declarations into one contract:

* a parameter every plugin declares with the same type is shown as it is;
* a parameter only some plugins declare is still shown, marked ``only with <plugin ids>``, so the planner knows it is
  not available everywhere; one declared everywhere but with different types is shown with the first plugin's type
  and says so;
* a parameter is required when every plugin declares it and at least one requires it (asking the user for a value is
  safe; leaving out one a device needs is not).

Result shapes are merged separately (``output_shapes.common_shape``). Nothing here changes a capability's risk,
permissions or confirmation: only what the planner is told about its parameters.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from typing import Any

#: Words added to a parameter's description when only some of the plugins offering the capability declare it.
ONLY_WITH = "only with"
#: Words added when every plugin declares the parameter but not with one type.
TYPE_DIFFERS = "the type differs between plugins; shown as declared by"


def _properties(schema: dict[str, Any]) -> dict[str, Any]:
    props = schema.get("properties")
    return props if isinstance(props, dict) else {}


def _type_of(spec: object) -> object:
    return spec.get("type") if isinstance(spec, dict) else None


def contract_parameters(offers: Sequence[tuple[str, object]]) -> dict[str, Any]:
    """One parameter schema for a capability from ``[(plugin_id, parameters schema), ...]``.

    Identical declarations (the usual case, and a single plugin) are returned unchanged. ``plugin_id`` labels the
    plugins in the ``only with`` note; the same plugin listed twice (two devices, one version) counts once. A schema
    that is not an object (a manifest without ``parameters``) counts as an empty one.
    """
    distinct: dict[str, tuple[set[str], dict[str, Any]]] = {}
    for plugin_id, offered in offers:
        schema: dict[str, Any] = offered if isinstance(offered, dict) else {}
        distinct.setdefault(json.dumps(schema, sort_keys=True, default=str), (set(), schema))[0].add(plugin_id)
    if len(distinct) <= 1:
        return next(iter(distinct.values()))[1] if distinct else {}

    declared = list(distinct.values())
    first = declared[0][1]
    merged: dict[str, Any] = {k: copy.deepcopy(v) for k, v in first.items() if k not in {"properties", "required"}}
    merged.setdefault("type", "object")

    names: list[str] = []
    for _, schema in declared:
        names += [n for n in _properties(schema) if n not in names]

    properties: dict[str, Any] = {}
    required: list[str] = []
    for name in names:
        holders = [(pids, schema) for pids, schema in declared if name in _properties(schema)]
        spec = copy.deepcopy(_properties(holders[0][1])[name])
        types = {json.dumps(_type_of(_properties(schema)[name])) for _, schema in holders}
        everywhere = len(holders) == len(declared) and len(types) == 1
        if not everywhere and isinstance(spec, dict):
            if len(holders) < len(declared):
                note = f"{ONLY_WITH} " + ", ".join(sorted(set().union(*(pids for pids, _ in holders))))
            else:  # every plugin has it, but not with one type: the first plugin's type is shown
                note = f"{TYPE_DIFFERS} " + ", ".join(sorted(declared[0][0]))
            spec["description"] = f"{spec['description']} ({note})" if spec.get("description") else note
        properties[name] = spec
        if everywhere and any(name in (schema.get("required") or []) for _, schema in declared):
            required.append(name)

    merged["properties"] = properties
    if required:
        merged["required"] = required
    return merged

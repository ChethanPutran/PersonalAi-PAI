"""The JSON Schema of the planner's answer, for constrained decoding.

The planning prompt asks for a JSON array of tasks. With a server that supports constrained decoding (the `local`
provider, vLLM) the answer can be limited to what the plan checker would accept anyway, so a whole class of re-plans
cannot happen. Two levels, each behind its own switch:

* ``capability_enum_schema`` (``orchestrator.constrain_capability_ids``): only ``capability`` is constrained, to the
  ids the planner was shown, so an invented id cannot be produced. Every other key is left open.
* ``plan_shape_schema`` (``orchestrator.constrain_plan_output``, design PAI-ORCH-034 4.6): the whole task shape. Each
  task is one of the shown capabilities with its own parameter object (listed names only, JSON types, ``one of:``
  values), a parameter that may take an earlier result accepts the ``{"$ref": {"task", "path"}}`` object, ids and
  ``depends_on`` entries are ``task_<n>``, and ``device`` is one of the online devices that offer the capability.
  With ``foreach`` on (PAI-ORCH-006 phase A), a step that may fan out takes a ``foreach`` field and ``{"$item": ...}``
  values, and a reference may carry ``"aggregate": "collect"``; which step really fans out is still checked in code.

What the schema deliberately does NOT constrain (the code decides, with a message the model can act on):
``required`` parameters (a missing value is a question for the user, never a value the grammar forces the model to
invent), free text (a pattern on text also blocks newlines on vLLM's grammar backend), and which ids ``depends_on``
names (a schema cannot refer to sibling values; ``_normalize_tasks`` refuses an unknown id), nor that a list has no
duplicates: vLLM's grammar backend refuses the WHOLE schema over ``uniqueItems`` (ISS-0451), and the code drops
duplicates in ``depends_on`` and ``covers`` anyway. A capability whose own
parameter schema is large is given an open parameter object, so the grammar stays small to compile.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from pai.planning.references import ITEM_KEY, MAX_POINTER_LEN, REF_KEY, Aggregator, ref_denied
from pai.planning.requirements import MAX_REQUIREMENTS, REQUIREMENT_ID_PATTERN

# The id shape the prompt's OUTPUT FORMAT shows. Later code renames steps (recovery `r<N>_`, stages `s<N>_`).
TASK_ID_PATTERN = "^task_[0-9]{1,3}$"
# A reference may name a step of this plan or of an earlier stage (`s1_task_1`, `r1_task_2`): any plain label.
REF_TASK_PATTERN = "^[A-Za-z0-9_]{1,64}$"
# A JSON Pointer ("" = the whole result).
POINTER_PATTERN = "^(/[^\\s]*)?$"
# A capability whose parameter schema is longer than this (as JSON) gets an open parameter object.
MAX_PARAMETER_SCHEMA_CHARS = 2500
# The whole schema above this size: every parameter object is left open (only the task shape is kept).
MAX_SCHEMA_CHARS = 60_000
# Longest step label / milestone label.
_LABEL_MAX = 120
_JSON_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object"})

# The one shape a reference may have (planning/references.py `parse_ref`).
REF_VALUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        REF_KEY: {
            "type": "object",
            "properties": {
                "task": {"type": "string", "pattern": REF_TASK_PATTERN},
                "path": {"type": "string", "maxLength": MAX_POINTER_LEN, "pattern": POINTER_PATTERN},
            },
            "required": ["task"],
            "additionalProperties": False,
        }
    },
    "required": [REF_KEY],
    "additionalProperties": False,
}


def _ref_schema(allow_aggregate: bool) -> dict[str, Any]:
    if not allow_aggregate:
        return REF_VALUE_SCHEMA
    body = dict(REF_VALUE_SCHEMA["properties"][REF_KEY])
    body["properties"] = {**body["properties"], "aggregate": {"enum": [a.value for a in Aggregator]}}
    return {**REF_VALUE_SCHEMA, "properties": {REF_KEY: body}}


def _item_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {ITEM_KEY: {"type": "string", "maxLength": MAX_POINTER_LEN, "pattern": POINTER_PATTERN}},
        "required": [ITEM_KEY],
        "additionalProperties": False,
    }


def _foreach_field_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "task": {"type": "string", "pattern": TASK_ID_PATTERN},
            "path": {"type": "string", "maxLength": MAX_POINTER_LEN, "pattern": POINTER_PATTERN},
        },
        "required": ["task"],
        "additionalProperties": False,
    }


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


def _value_schema(spec: Any) -> dict[str, Any]:
    """The literal values one declared parameter takes: its JSON type and its ``one of:`` list, nothing else (lengths,
    ranges and formats stay with the code checks and the plugin)."""
    if not isinstance(spec, dict):
        return {}
    out: dict[str, Any] = {}
    kind = spec.get("type")
    if isinstance(kind, str) and kind in _JSON_TYPES:
        out["type"] = kind
    enum = spec.get("enum")
    if isinstance(enum, list) and enum and all(isinstance(v, (str, int, float, bool)) for v in enum):
        out = {"enum": list(dict.fromkeys(enum))}  # the listed values say the type too
    return out


def _closed(properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "additionalProperties": False}


def parameters_schema(
    capability: str, declared: Any, allow_references: bool, allow_foreach: bool = False
) -> dict[str, Any]:
    """The parameter object of one capability: its listed names with their types and values, a reference object where
    one is allowed (never into the families and parameters `ref_denied` names), no other name unless the capability
    itself takes extra ones (`additionalProperties`, or `text.format`'s placeholder values)."""
    from pai.planning.data_ops import NAMED_VALUE_CAPABILITIES

    if not isinstance(declared, dict):
        return {"type": "object"}
    props = declared.get("properties")
    if not isinstance(props, dict) or not props:
        return {"type": "object"} if declared.get("additionalProperties", True) else _closed({})
    fans_out = allow_references and allow_foreach and _may_fan_out(capability)
    out: dict[str, Any] = {}
    for name, spec in props.items():
        value = _value_schema(spec)
        if allow_references and ref_denied(capability, str(name), lenient_server_file=True) is None:
            options = [value, _ref_schema(allow_foreach), *([_item_schema()] if fans_out else [])]
            value = {"anyOf": options} if value else {}
        out[str(name)] = value
    if declared.get("additionalProperties") or capability in NAMED_VALUE_CAPABILITIES:
        return {"type": "object", "properties": out}
    return _closed(out)


def _may_fan_out(capability: str) -> bool:
    from pai.planning.stage_first import only_reads

    return only_reads(capability)


def _task_schema(
    capability: str, parameters: dict[str, Any], devices: list[str], foreach: bool = False
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "id": {"type": "string", "pattern": TASK_ID_PATTERN},
        "name": {"type": "string", "maxLength": _LABEL_MAX},
        "capability": {"const": capability},
        "parameters": parameters,
        "depends_on": {"type": "array", "items": {"type": "string", "pattern": TASK_ID_PATTERN}},
        "milestone": {"type": "string", "maxLength": _LABEL_MAX},
        # the requirement ids the step does (PAI-ORCH-035 4.1); optional, checked by code
        "covers": {
            "type": "array",
            "items": {"type": "string", "pattern": REQUIREMENT_ID_PATTERN},
            "maxItems": MAX_REQUIREMENTS,
        },
    }
    if devices:
        props["device"] = {"enum": devices}
    if foreach:
        props["foreach"] = _foreach_field_schema()
    return {
        "type": "object",
        "properties": props,
        "required": ["id", "name", "capability", "parameters", "depends_on"],
        "additionalProperties": False,
    }


def _device_names(entry: Any, devices: Iterable[Mapping[str, Any]]) -> list[str]:
    """The online devices that offer this capability, by name (a built-in runs on the server: none)."""
    targets = entry.get("targets") if isinstance(entry, dict) else None
    offering = {str(t.get("device_id")) for t in targets or [] if isinstance(t, dict)}
    return sorted({str(d["name"]) for d in devices if d.get("name") and str(d.get("id")) in offering})


def plan_shape_schema(
    shown: Mapping[str, Any],
    capability_ids: Iterable[str],
    *,
    allow_references: bool,
    allow_foreach: bool = False,
    devices: Iterable[Mapping[str, Any]] = (),
    max_parameter_schema_chars: int = MAX_PARAMETER_SCHEMA_CHARS,
    max_schema_chars: int = MAX_SCHEMA_CHARS,
) -> dict[str, Any]:
    """The whole plan: an array of at least one task, each exactly one of ``capability_ids`` with its own parameter
    object (from the entry in ``shown``; an id without an entry gets an open object). ``devices`` are the user's online
    devices (``{id, name}``), offered per capability in the ``device`` field."""
    online = [d for d in devices if isinstance(d, Mapping)]
    ids = sorted(set(capability_ids))

    def build(open_parameters: bool) -> dict[str, Any]:
        variants = []
        for cap in ids:
            entry = shown.get(cap)
            params: dict[str, Any] = {"type": "object"}
            if not open_parameters and isinstance(entry, dict):
                params = parameters_schema(cap, entry.get("parameters"), allow_references, allow_foreach)
                if len(json.dumps(params)) > max_parameter_schema_chars:
                    params = {"type": "object"}
            foreach = allow_references and allow_foreach and _may_fan_out(cap)
            variants.append(_task_schema(cap, params, _device_names(entry, online), foreach))
        return {"type": "array", "minItems": 1, "items": {"anyOf": variants}}

    schema = build(open_parameters=False)
    if len(json.dumps(schema)) > max_schema_chars:
        schema = build(open_parameters=True)
    return schema

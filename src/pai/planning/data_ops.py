"""Plan-time checks for the data operations `data.select` and `text.format` (design PAI-ORCH-034, 4.1 and 4.2).

What the planner's plan is checked for, before anything runs (pure: no I/O, no model):

* `data.select`: `items` is a reference to a list; `where` / `sort_by` name fields the producer's declared items
  really have (refused with the list of real field names, the did-you-mean style); the shape of its result is derived
  from those items, so `/first/name` is checked like any other reference.
* `text.format`: every `{name}` of the template has a value and every value is used; values are literals or
  references (never objects), and at least one is a reference (a template of literals alone is the model writing the
  text itself, which `_ungrounded_content` exists to stop).
* A reference to a `data.select` over a `files.list` keeps the file-handle rule (`artifacts.selected_reference_problem`).

The values of `text.format` are top-level parameters named after their placeholders, because a reference is always a
whole top-level parameter value (`planning/references.py`); a `values` object is flattened into them first.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pai.dataops.format import FORMAT_ID, MAX_VALUES, RESERVED_NAMES, placeholders
from pai.dataops.select import FIELD_NAME, SELECT_ID, SelectOp, parse_clauses
from pai.planning.artifacts import LIST_ITEMS_POINTER, LIST_PRODUCERS, selected_reference_problem
from pai.planning.output_shapes import resolve_shape
from pai.planning.references import REF_KEY, TaskRef, is_ref, parse_ref

#: capabilities that take named values as extra top-level parameters (each may hold a reference)
NAMED_VALUE_CAPABILITIES = frozenset({FORMAT_ID})
_VALUES_KEY = "values"
_MAX_FIELDS_SHOWN = 12


def normalize_parameters(capability: str, params: dict[str, Any]) -> dict[str, Any]:
    """`text.format` written with a `values` object: its entries become top-level parameters (a reference must be a
    whole parameter value). Anything else, or a name that collides with a setting, is left for the checks to refuse."""
    values = params.get(_VALUES_KEY)
    if capability not in NAMED_VALUE_CAPABILITIES or not isinstance(values, dict):
        return params
    if any(k in params or k in RESERVED_NAMES for k in values):
        return params
    rest = {k: v for k, v in params.items() if k != _VALUES_KEY}
    return {**rest, **values}


def accepts_named_values(capability: str) -> bool:
    """A capability whose extra (undeclared) parameters are named values that may hold references."""
    return capability in NAMED_VALUE_CAPABILITIES


def selection_source(params: Mapping[str, Any]) -> TaskRef | None:
    """The reference a data.select reads its items from (None when `items` is not a well-formed reference)."""
    value = params.get("items")
    if not is_ref(value):
        return None
    try:
        return parse_ref(value)
    except ValueError:
        return None


def item_schema(shape: Mapping[str, Any] | None, pointer: str) -> dict[str, Any] | None:
    """The declared schema of ONE item of the list at `pointer` in a producer's result shape (None = not declared)."""
    exists, node = resolve_shape(dict(shape) if isinstance(shape, Mapping) else None, pointer)
    if not exists or not isinstance(node, dict) or node.get("type") != "array":
        return None
    items = node.get("items")
    return items if isinstance(items, dict) else None


def selection_shape(item: dict[str, Any] | None) -> dict[str, Any]:
    """The result shape of a data.select whose items have schema `item` (open where the item is not declared)."""
    props: dict[str, Any] = {
        "items": {"type": "array", **({"items": item} if item else {})},
        "count": {"type": "integer"},
        "matched": {"type": "integer"},
        "skipped": {"type": "integer"},
    }
    if item:
        props["first"] = item
    return {"type": "object", "properties": props, "additionalProperties": not item}


def _declared_fields(item: dict[str, Any] | None) -> list[str] | None:
    props = (item or {}).get("properties")
    if (item or {}).get("type") != "object" or not isinstance(props, dict) or not props:
        return None
    return list(props)


def _enum_problem(item: dict[str, Any] | None, field: str, op: SelectOp, value: object) -> str | None:
    """An `eq`/`ne` against a value the field can never hold (`kind eq "pdf"` when kind is file or dir): the selection
    would always be empty (or everything), so it is refused with the values the field does hold."""
    if op not in (SelectOp.EQ, SelectOp.NE) or not isinstance(value, str):
        return None
    prop = ((item or {}).get("properties") or {}).get(field)
    enum = prop.get("enum") if isinstance(prop, dict) else None
    if not isinstance(enum, list) or not enum or value.casefold() in {str(v).casefold() for v in enum}:
        return None
    return (
        f"`where` field {field!r} is always one of {', '.join(str(v) for v in enum)}, never {value!r}; match another "
        'field instead (a file type is its name: {"field": "name", "op": "matches_glob", "value": "*.pdf"})'
    )


def _field_problem(name: str, what: str, fields: list[str] | None, producer: str | None) -> str | None:
    if fields is None or name in fields:
        return None
    shown = ", ".join(fields[:_MAX_FIELDS_SHOWN])
    return f"{what} {name!r} is not a field of the items of {producer or 'that list'}; the fields are: {shown}"


def select_problem(
    params: Mapping[str, Any],
    producer_of: Callable[[str], str | None],
    shape_of: Callable[[str], dict[str, Any] | None],
) -> str | None:
    """Why a data.select step cannot run as planned (None = fine). `producer_of` / `shape_of` give a step id's
    capability and declared result shape."""
    src = selection_source(params)
    if src is None:
        return (
            '`items` must be a reference to a list result of an earlier step, e.g. {"$ref": {"task": "task_1", '
            '"path": "/items"}}; a list written in the plan needs no selecting'
        )
    try:
        clauses = parse_clauses(params.get("where"))
    except ValueError as err:
        return str(err)
    sort_by = params.get("sort_by")
    if sort_by is not None and (not isinstance(sort_by, str) or not FIELD_NAME.match(sort_by)):
        return f"`sort_by` {sort_by!r} must be a plain top-level field name"
    producer = producer_of(src.task)
    named = [c.field for c in clauses if c.field] + ([sort_by] if isinstance(sort_by, str) else [])
    if named and producer in LIST_PRODUCERS and src.pointer == LIST_PRODUCERS[producer]:
        # A listing's `entries` are plain names on every platform that returns a list (files_server); its `items`
        # carry the fields. Said here because two platforms that disagree on `entries` leave it undeclared.
        return (
            f"`{src.pointer}` of {producer} holds plain names with no fields ({named} cannot be read from them): "
            f'use {{"$ref": {{"task": "{src.task}", "path": "{LIST_ITEMS_POINTER}"}}}} (objects with name, '
            "kind, size, modified) as the source and read /first/name"
        )
    item = item_schema(shape_of(src.task), src.pointer)
    if item is not None and item.get("type") not in (None, "object"):
        if named:
            return (
                f"the items of {producer or 'that list'} at {src.pointer or '/'} are plain {item.get('type')} values "
                f"with no fields: leave out `field`/`sort_by` (not {named})"
            )
    fields = _declared_fields(item)
    for clause in clauses:
        if clause.field is not None:
            why = _field_problem(clause.field, "`where` field", fields, producer) or _enum_problem(
                item, clause.field, clause.op, clause.value
            )
            if why:
                return why
    if isinstance(sort_by, str):
        return _field_problem(sort_by, "`sort_by`", fields, producer)
    return None


def format_problem(params: Mapping[str, Any]) -> str | None:
    """Why a text.format step cannot run as planned (None = fine)."""
    template = params.get("template")
    if not isinstance(template, str) or not template.strip():
        return "`template` is the text to build, with a {name} placeholder for each value"
    if _VALUES_KEY in params:
        return (
            "give each value as its own parameter named after its placeholder (template + one parameter per {name}), "
            "not inside `values`"
        )
    names = placeholders(template)
    values = {k: v for k, v in params.items() if k not in RESERVED_NAMES}
    unknown = [n for n in names if n not in values]
    unused = [k for k in values if k not in names]
    if not names:
        return "the template has no {name} placeholder: text.format builds text FROM earlier results"
    if unknown:
        return f"the template names {unknown} but no parameter gives them a value"
    if unused:
        return f"parameters {unused} are not placeholders of the template (use each as {{name}} or drop it)"
    if len(values) > MAX_VALUES:
        return f"at most {MAX_VALUES} values"
    for name, value in values.items():
        if (isinstance(value, dict) and REF_KEY not in value) or isinstance(value, list):
            return f"value {name!r} must be a literal or a reference to ONE field of an earlier result"
    if not any(is_ref(v) for v in values.values()):
        return (
            "no value is taken from an earlier step: text.format is for combining results; text you write yourself "
            "goes straight into the parameter that needs it"
        )
    return None


def plan_problem(
    capability: str,
    params: Mapping[str, Any],
    producer_of: Callable[[str], str | None],
    shape_of: Callable[[str], dict[str, Any] | None],
) -> str | None:
    """The plan-time check of one data-operation step (None for any other capability)."""
    if capability == SELECT_ID:
        return select_problem(params, producer_of, shape_of)
    if capability == FORMAT_ID:
        return format_problem(params)
    return None


def selection_output_shape(
    select_params: Mapping[str, Any],
    producer_of: Callable[[str], str | None],
    shape_of: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any]:
    """The result shape of one planned data.select, derived from what its items are declared to be."""
    src = selection_source(select_params)
    if src is None:
        return selection_shape(None)
    return selection_shape(item_schema(shape_of(src.task), src.pointer))


def selected_file_problem(
    producer_params: Mapping[str, Any] | None,
    producer_of: Callable[[str], str | None],
    consumer: str,
    param: str,
    pointer: str,
) -> str | None:
    """The file-handle check of a reference to a SELECTOR step (data.select), given that step's parameters: a
    selection of a listing is checked as the listing would be (`artifacts.selected_reference_problem`)."""
    src = selection_source(producer_params or {})
    source = producer_of(src.task) if src else None
    return selected_reference_problem(source, src.pointer if src else "", consumer, param, pointer)

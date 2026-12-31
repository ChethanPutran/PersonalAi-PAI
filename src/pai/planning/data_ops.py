"""Plan-time checks for the data operations `data.select` and `text.format` (design PAI-ORCH-034, 4.1 and 4.2).

What the planner's plan is checked for, before anything runs (pure: no I/O, no model):

* `data.select`: `items` is a reference to a list; `where` / `sort_by` name fields the producer's declared items
  really have (refused with the list of real field names, the did-you-mean style); the shape of its result is derived
  from those items, so `/first/name` is checked like any other reference.
* `text.format`: every `{name}` of the template has a value and every value is used; values are literals or
  references (never objects), and at least one is a reference (a template of literals alone is the model writing the
  text itself, which `_ungrounded_content` exists to stop).
* A reference to a `data.select` over a `files.list` keeps the file-handle rule (`artifacts.selected_reference_problem`).
* Text a step should save but the model wrote itself (`GoalDecomposer._ungrounded_content`): the correction carries a
  `text.format` outline over the REAL text fields of the earlier steps (`format_outline`), so the retry converges.
* A goal that asks for "the biggest / most / newest ..." one, answered with a fixed item (`/containers/0/name`) of a list
  the producer did not sort: refused with the `data.select` that picks it (`superlative_pick_problem`).

The values of `text.format` are top-level parameters named after their placeholders, because a reference is always a
whole top-level parameter value (`planning/references.py`); a `values` object is flattened into them first.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from pai.dataops.format import FORMAT_ID, MAX_VALUES, RESERVED_NAMES, placeholders
from pai.dataops.select import FIELD_NAME, SELECT_ID, SelectOp, parse_clauses
from pai.planning.artifacts import LIST_ITEMS_POINTER, LIST_PRODUCERS, selected_reference_problem
from pai.planning.output_shapes import resolve_shape, text_paths
from pai.planning.references import REF_KEY, TaskRef, is_ref, parse_ref

#: capabilities that take named values as extra top-level parameters (each may hold a reference)
NAMED_VALUE_CAPABILITIES = frozenset({FORMAT_ID})
_VALUES_KEY = "values"
_MAX_FIELDS_SHOWN = 12
_MAX_TOOLS_SHOWN = 2  # that have the missing field
#: goal wording that asks for ONE item ranked by a value ("the one using the most memory", "the 3 largest logs");
#: "at most" is a limit, not a ranking
_SUPERLATIVE = re.compile(r"(?<!\bat )\b(?:most|biggest|largest|newest|oldest|top)\b", re.I)
#: producer parameters that already put its list in a chosen order (files.list sort/order, process.list sort)
_ORDERING_PARAMETERS = ("sort", "sort_by", "order")
#: text fields that hold a time, so they rank too ("newest", "oldest")
_TIME_FIELD = re.compile(r"(?:modified|created|updated|started|date|time)", re.I)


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


def _tools_with_field(name: str, producer: str | None, available: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Tools of the producer's family whose list items do have the field (``docker.stats`` knows the memory use that
    ``docker.ps`` does not)."""
    if not producer:
        return []
    family = producer.split(".", 1)[0] + "."
    found: list[str] = []
    for capability in sorted(available):
        lists = ((available[capability].get("output") or {}).get("properties") or {}).values()
        if (
            capability != producer
            and capability.startswith(family)
            and any(isinstance(shape, dict) and name in (_declared_fields(shape.get("items")) or ()) for shape in lists)
        ):
            found.append(capability)
    return found[:_MAX_TOOLS_SHOWN]


def _field_problem(
    name: str,
    what: str,
    fields: list[str] | None,
    producer: str | None,
    available: Mapping[str, Mapping[str, Any]],
) -> str | None:
    if fields is None or name in fields:
        return None
    shown = ", ".join(fields[:_MAX_FIELDS_SHOWN])
    others = _tools_with_field(name, producer, available)
    instead = (
        f". {others[0]} has {name!r}: put a {others[0]} step in the place of the {producer} step (or beside it, when its "
        f"result is needed too) and take the items from THAT step"
        if others
        else ""
    )
    return f"{what} {name!r} is not a field of the items of {producer or 'that list'}; the fields are: {shown}{instead}"


def select_problem(
    params: Mapping[str, Any],
    producer_of: Callable[[str], str | None],
    shape_of: Callable[[str], dict[str, Any] | None],
    available: Mapping[str, Mapping[str, Any]] | None = None,
) -> str | None:
    """Why a data.select step cannot run as planned (None = fine). `producer_of` / `shape_of` give a step id's
    capability and declared result shape; `available` (the user's tools) lets the answer name one that has the field."""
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
            why = _field_problem(clause.field, "`where` field", fields, producer, available or {}) or _enum_problem(
                item, clause.field, clause.op, clause.value
            )
            if why:
                return why
    if isinstance(sort_by, str):
        return _field_problem(sort_by, "`sort_by`", fields, producer, available or {})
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
    available: Mapping[str, Mapping[str, Any]] | None = None,
) -> str | None:
    """The plan-time check of one data-operation step (None for any other capability)."""
    if capability == SELECT_ID:
        return select_problem(params, producer_of, shape_of, available)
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


def _rankable_fields(item: dict[str, Any] | None) -> list[str]:
    """Fields of a declared list item that a `data.select` can sort by: numbers, and text fields that hold a time."""
    props = (item or {}).get("properties")
    if not isinstance(props, dict):
        return []
    out: list[str] = []
    for name, spec in props.items():
        kind = spec.get("type") if isinstance(spec, dict) else None
        if kind in ("number", "integer") or (kind == "string" and _TIME_FIELD.search(name)):
            out.append(name)
    return out[:_MAX_FIELDS_SHOWN]


def superlative_pick_problem(
    goal: str,
    producer: str | None,
    producer_params: Mapping[str, Any] | None,
    shape: Mapping[str, Any] | None,
    ref_task: str,
    pointer: str,
) -> str | None:
    """A reference that takes item N of a list as "the biggest / most / newest" one (None = fine).

    `/containers/0/name` of an unsorted `docker.stats` is the first container docker printed, not the one using the most
    memory. Refused only when the goal asks for a ranked item, the producer is not a `data.select` and was not asked to
    sort, and its declared items have a field to rank by; the text shows the `data.select` that picks it in code."""
    if not _SUPERLATIVE.search(goal or "") or producer is None or producer == SELECT_ID:
        return None
    if any(k in (producer_params or {}) for k in _ORDERING_PARAMETERS):
        return None
    tokens = (pointer or "").split("/")[1:]
    for index, token in enumerate(tokens):
        if not token.isdigit():
            continue
        list_pointer = "".join(f"/{t}" for t in tokens[:index])
        fields = _rankable_fields(item_schema(shape, list_pointer))
        if not fields:
            return None
        rest = "".join(f"/{t}" for t in tokens[index + 1 :])
        return (
            f"{pointer!r} is simply item {token} of the {producer} list, in the order it came back, but the goal asks "
            f"for the biggest / most / newest one. Pick it in code: add a {SELECT_ID} step with items = "
            f'{{"$ref": {{"task": "{ref_task}", "path": "{list_pointer}"}}}}, sort_by = one of {", ".join(fields)}, '
            f'order = "desc" (biggest, most, newest first; "asc" for the smallest or oldest), first = 1 (or how many '
            f"the goal asks for), and reference that step's /first{rest} instead"
        )
    return None


#: the id the outline gives its text.format step (the model may rename it)
OUTLINE_TASK_ID = "task_text"
_PLACEHOLDER_WORD = re.compile(r"[^a-z0-9]+")


def _placeholder(capability: str, taken: set[str]) -> str:
    """A {name} for one source: the capability's last word (`git.status` -> status), unique, never a setting name."""
    base = _PLACEHOLDER_WORD.sub("_", capability.rsplit(".", 1)[-1].lower()).strip("_") or "value"
    if not base[0].isalpha():
        base = f"v_{base}"
    name, n = base, 2
    while name in taken or name in RESERVED_NAMES:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def format_outline(task_id: str, parameter: str, sources: list[tuple[str, str, dict[str, Any] | None]]) -> str | None:
    """A concrete text.format step over the real text fields of `sources` ((step id, capability, declared result)),
    and how `parameter` of `task_id` then reads it. None when no source declares a text field (nothing to point at)."""
    taken: set[str] = set()
    values: list[tuple[str, str, str]] = []
    for source_id, capability, shape in sources:
        paths = text_paths(shape)
        if paths and len(values) < MAX_VALUES:
            values.append((_placeholder(capability, taken), source_id, paths[0]))
    if not values:
        return None
    template = "\\n\\n".join(f"{name.replace('_', ' ').title()}:\\n{{{name}}}" for name, _, _ in values)
    refs = ", ".join(f'"{name}": {{"$ref": {{"task": "{src}", "path": "{path}"}}}}' for name, src, path in values)
    after = ", ".join(f'"{src}"' for _, src, _ in values)
    return (
        f'Build it from the real results with one {FORMAT_ID} step: {{"id": "{OUTLINE_TASK_ID}", "capability": '
        f'"{FORMAT_ID}", "depends_on": [{after}], "parameters": {{"template": "{template}", {refs}}}}} (change the '
        f"headings, keep one {{name}} per value), then in {task_id} write "
        f'"{parameter}": {{"$ref": {{"task": "{OUTLINE_TASK_ID}", "path": "/text"}}}}.'
    )

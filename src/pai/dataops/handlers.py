"""`data.select`, `text.format` and `text.render_list`: the pure-code plan tools (handlers and their schemas).

`data.select` and `text.format` are the plan operations of design PAI-ORCH-034, sections 4.1 and 4.2.

Both are LOW risk, never ask, call no model and touch nothing outside their parameters. Taint is a pass-through
(`planning/taint.py` PASS_THROUGH_OUTPUT_IDS): the result is untrusted exactly when an input read by `$ref` is, so
selecting or formatting never makes outsider text trusted. Plan-time checks (field names against the producer's
declared items, placeholders against the given values, file handles of a selected listing entry) live in
`planning/data_ops.py`.
"""

from __future__ import annotations

from typing import Any

from pai.dataops import render as list_render
from pai.dataops.format import DEFAULT_MAX_CHARS, FORMAT_ID, HARD_MAX_CHARS, format_text, format_values
from pai.dataops.select import MAX_CLAUSES, MAX_FIRST, SELECT_ID, SelectOp, SortOrder, select_items
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_metadata import register_keywords

SELECT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "description": "the selected items, unchanged, in the order asked for"},
        "count": {"type": "integer", "description": "items returned"},
        "matched": {"type": "integer", "description": "items that matched before `first` cut the list"},
        "first": {"description": "the first selected item (same shape as an item), or null when nothing matched"},
        "skipped": {"type": "integer", "description": "items left out because a value could not be compared"},
    },
    "required": ["items", "count", "matched", "first", "skipped"],
}

SELECT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "description": 'The list to select from: ALWAYS a reference, {"$ref": {"task": "<id>", "path": "/items"}}.',
        },
        "where": {
            "type": "array",
            "maxItems": MAX_CLAUSES,
            "description": (
                f"At most {MAX_CLAUSES} clauses, ALL must hold. Each is "
                '{"field": "<item field>", "op": "<operator>", "value": <literal>}; operators: '
                + ", ".join(o.value for o in SelectOp)
                + ". Numbers compare as numbers, ISO dates as times, text ignores case. Omit field for a list of plain values."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string"},
                    "op": {"type": "string", "enum": [o.value for o in SelectOp]},
                    "value": {"description": "a literal: text, number or true/false"},
                },
                "required": ["op", "value"],
            },
        },
        "sort_by": {"type": "string", "description": "Item field to sort by (omit for a list of plain values)."},
        "order": {
            "type": "string",
            "enum": [o.value for o in SortOrder],
            "description": "desc = biggest/newest first.",
        },
        "first": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_FIRST,
            "description": f"Keep only the first N after sorting (1 to {MAX_FIRST}).",
        },
    },
    "required": ["items"],
}

FORMAT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "the built text"},
        "chars": {"type": "integer"},
        "truncated": {"type": "boolean", "description": "true when a value or the whole text was cut"},
        "truncated_values": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "chars", "truncated", "truncated_values"],
}

FORMAT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "template": {
            "type": "string",
            "description": (
                'The text with {name} placeholders, e.g. "github.com: {gh}\\npypi.org: {pypi}". Every other parameter '
                'is a value named after its placeholder: a literal or {"$ref": {"task": "<id>", "path": "/field"}}.'
            ),
        },
        "max_chars": {
            "type": "integer",
            "minimum": 1,
            "maximum": HARD_MAX_CHARS,
            "description": f"Default {DEFAULT_MAX_CHARS}, at most {HARD_MAX_CHARS}.",
        },
    },
    "required": ["template"],
}

# The capability selector groups by the part before the dot, so the words go to those families.
register_keywords(
    "data",
    "select pick filter choose newest latest oldest biggest largest smallest exited stopped failed running "
    "first top which one sort where matching every",
)
register_keywords("text", "format template combine report line lines per each one line per host summary table")


def build_dataops_capabilities() -> list[BuiltinCapability]:
    """The two capabilities (they need nothing from the application)."""

    async def _select(params: dict[str, Any], **_: Any) -> dict[str, Any]:
        result = select_items(
            params.get("items"),
            where=params.get("where"),
            sort_by=params.get("sort_by"),
            order=params.get("order"),
            first=params.get("first"),
        )
        return result.model_dump()

    async def _format(params: dict[str, Any], **_: Any) -> dict[str, Any]:
        result = format_text(params.get("template"), format_values(params), max_chars=params.get("max_chars"))
        return result.model_dump()

    return [
        BuiltinCapability(
            id=SELECT_ID,
            description=(
                "Pick items out of a LIST result of an earlier task, in code: filter (where), sort (sort_by, order) "
                'and keep the first N. Use it for "the newest", "the biggest", "the one that exited". `items` is a '
                "$ref to the list (e.g. /items of files.list, /containers of docker.ps); field names are the item "
                "fields of that list. A later step reads /first/<field> (e.g. /first/name) or /items. A selected "
                "files.list item's /first/name is still a file on the device that listed it. Not needed to take the first "
                "item as it came: reference /<list>/0 of the earlier step."
            ),
            parameters=SELECT_PARAMETERS,
            output=SELECT_OUTPUT,
            handler=_select,
            timeout_seconds=10,
        ),
        BuiltinCapability(
            id=FORMAT_ID,
            description=(
                "Build ONE text from a fixed template and several earlier results, in code (no model): `template` "
                'with {name} placeholders and one more parameter per placeholder, e.g. {"template": "github.com: '
                '{gh}\\npypi.org: {pypi}", "gh": {"$ref": {"task": "task_1", "path": "/reachable"}}, "pypi": '
                '{"$ref": ...}}. Values are text, numbers, true/false or lists (one line per item, no text.render_list before it); pass its '
                '{"$ref": {"task": "<id>", "path": "/text"}} on to a file or note instead of writing the text yourself.'
            ),
            parameters=FORMAT_PARAMETERS,
            output=FORMAT_OUTPUT,
            handler=_format,
            timeout_seconds=10,
        ),
    ]


# --- text.render_list (moved from pai.textlist.builtins) ---
# A list result (`maps.search_places` /results, `web.search` /results) cannot be passed to a text parameter such as
# the body of a note, and nothing converts it silently (ISS-0298). The planner adds this step and passes its `/text`
# on. The text is built from untrusted items, so the result is NOT on the taint allow-list: a write that uses it asks
# the user again, once only.

RENDER_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "the rendered list, one item per line (or per separator)"},
        "count": {"type": "integer", "description": "items rendered"},
        "dropped": {"type": "integer", "description": "items left out (max_items / max_chars)"},
        "truncated": {"type": "boolean"},
        "missing_fields": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "count", "dropped"],
}

RENDER_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "description": 'The list to render (normally {"$ref": {"task": "<id>", "path": "/results"}}).',
        },
        "field": {"type": "string", "description": "Take this field of each object item (e.g. name)."},
        "fields": {"type": "array", "items": {"type": "string"}, "description": "Several fields, joined by ', '."},
        "template": {
            "type": "string",
            "description": 'One line per item using only item fields, e.g. "- {name} ({address})". An unknown field renders empty and is reported.',
        },
        "separator": {"type": "string", "description": "Between items (default: a new line)."},
        "max_items": {
            "type": "integer",
            "minimum": 1,
            "maximum": list_render.HARD_MAX_ITEMS,
            "description": f"Default {list_render.DEFAULT_MAX_ITEMS}, at most {list_render.HARD_MAX_ITEMS}.",
        },
        "max_chars": {
            "type": "integer",
            "minimum": 1,
            "maximum": list_render.HARD_MAX_CHARS,
            "description": f"Default {list_render.DEFAULT_MAX_CHARS}, at most {list_render.HARD_MAX_CHARS}.",
        },
    },
    "required": ["items"],
}

# The capability selector groups by the part before the dot ("text"), so the words go to that family.
register_keywords("text", "list render format bullet bullets lines shops places results note body join")


def build_render_capabilities() -> list[BuiltinCapability]:
    """The capability (needs nothing from the application)."""

    async def _render(params: dict[str, Any], **_: Any) -> dict[str, Any]:
        fields = params.get("fields")
        result = list_render.render_list(
            params.get("items"),
            field=params.get("field") if isinstance(params.get("field"), str) else None,
            fields=fields if isinstance(fields, list) else None,
            template=params.get("template") if isinstance(params.get("template"), str) else None,
            separator=params.get("separator") if isinstance(params.get("separator"), str) else None,
            max_items=params.get("max_items"),
            max_chars=params.get("max_chars"),
        )
        return result.model_dump()

    return [
        BuiltinCapability(
            id="text.render_list",
            description=(
                "Turn a LIST result of an earlier task (places, search hits, file names) into plain text, with no model. "
                "A list can never fill a text parameter (a note body, a file's content): put this step between them and "
                'pass its {"$ref": {"task": "<id>", "path": "/text"}}. `items` takes the list; `template` like '
                '"- {name} ({address})" or `field` picks what to show per item; the result says how many items were left '
                "out (`dropped`)."
            ),
            parameters=RENDER_PARAMETERS,
            output=RENDER_OUTPUT,
            handler=_render,
            timeout_seconds=10,
        )
    ]

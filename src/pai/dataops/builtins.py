"""`data.select` and `text.format`: pure-code plan operations (design PAI-ORCH-034, sections 4.1 and 4.2).

Both are LOW risk, never ask, call no model and touch nothing outside their parameters. Taint is a pass-through
(`planning/taint.py` PASS_THROUGH_OUTPUT_IDS): the result is untrusted exactly when an input read by `$ref` is, so
selecting or formatting never makes outsider text trusted. Plan-time checks (field names against the producer's
declared items, placeholders against the given values, file handles of a selected listing entry) live in
`planning/data_ops.py`.
"""

from __future__ import annotations

from typing import Any

from pai.dataops.format import DEFAULT_MAX_CHARS, FORMAT_ID, HARD_MAX_CHARS, format_text, format_values
from pai.dataops.select import MAX_CLAUSES, MAX_FIRST, SELECT_ID, SelectOp, SortOrder, select_items
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_metadata import register_keywords
from pai.orchestration.builtin_plugins import BuiltinPlugin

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
                "files.list item's /first/name is still a file on the device that listed it."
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
                '{"$ref": ...}}. Values are text, numbers, true/false or lists (one line per item); pass its '
                '{"$ref": {"task": "<id>", "path": "/text"}} on to a file or note instead of writing the text yourself.'
            ),
            parameters=FORMAT_PARAMETERS,
            output=FORMAT_OUTPUT,
            handler=_format,
            timeout_seconds=10,
        ),
    ]


PLUGIN = BuiltinPlugin(
    id="data_ops",
    title="Plan data operations",
    prefixes=(SELECT_ID, FORMAT_ID),
    build=lambda deps: build_dataops_capabilities(),
)

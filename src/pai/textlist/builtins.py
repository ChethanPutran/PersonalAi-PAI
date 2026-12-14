"""`text.render_list`: turn a list result of an earlier task into plain text (no model, pure code).

Why it exists: a list result (`maps.search_places` /results, `web.search` /results) cannot be passed to a text
parameter such as the body of a note, and nothing converts it silently (ISS-0298). The planner adds this step and
passes its `/text` on. The text is built from untrusted items, so the result is NOT on the taint allow-list: a write
that uses it asks the user again, once only.
"""

from __future__ import annotations

from typing import Any

from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_metadata import register_keywords
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.textlist.render import (
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_ITEMS,
    HARD_MAX_CHARS,
    HARD_MAX_ITEMS,
    render_list,
)

OUTPUT: dict[str, Any] = {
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

PARAMETERS: dict[str, Any] = {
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
            "maximum": HARD_MAX_ITEMS,
            "description": f"Default {DEFAULT_MAX_ITEMS}, at most {HARD_MAX_ITEMS}.",
        },
        "max_chars": {
            "type": "integer",
            "minimum": 1,
            "maximum": HARD_MAX_CHARS,
            "description": f"Default {DEFAULT_MAX_CHARS}, at most {HARD_MAX_CHARS}.",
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
        result = render_list(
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
            parameters=PARAMETERS,
            output=OUTPUT,
            handler=_render,
            timeout_seconds=10,
        )
    ]


PLUGIN = BuiltinPlugin(
    id="text_render",
    title="Text lists",
    prefixes=("text.render_list",),
    build=lambda deps: build_render_capabilities(),
)

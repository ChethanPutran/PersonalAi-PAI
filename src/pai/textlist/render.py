"""Pure list-to-text rendering behind ``text.render_list`` (no model, no I/O).

A list result (search hits, places, file names) cannot fill a text parameter: nothing converts it automatically on
purpose. This module is the explicit conversion. Everything in the list is untrusted data (it may come from a web page
or a map), so formatting is deliberately tiny: a template may only name top-level fields as ``{name}``; there is no
attribute access, indexing or format spec, so a template cannot reach anything but the item's own fields. Limits are
always reported (``dropped``, ``truncated``), never silent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_MAX_ITEMS = 50
HARD_MAX_ITEMS = 200
DEFAULT_MAX_CHARS = 8_000
HARD_MAX_CHARS = 20_000
MAX_VALUE_CHARS = 500  # one field value; a longer one is cut with an ellipsis
MAX_TEMPLATE_CHARS = 500
MAX_SEPARATOR_CHARS = 20
FIELD_JOINER = ", "
#: keys tried, in order, for an object item when the caller named no field and no template
DEFAULT_ITEM_KEYS = ("name", "title", "label", "text")

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class RenderResult(BaseModel):
    """What ``text.render_list`` returns (mirrored by OUTPUT_SCHEMA in builtins.py)."""

    text: str
    count: int = Field(description="items rendered into the text")
    dropped: int = Field(description="items left out because of max_items or max_chars")
    truncated: bool = Field(default=False, description="true when anything was left out or cut")
    missing_fields: list[str] = Field(default_factory=list, description="named fields some item did not have")


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: max(limit - 1, 0)] + "…"


def _scalar(value: Any) -> str:
    """One field value as a single line (control characters and line breaks become spaces, length bounded)."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool | int | float):
        text = json.dumps(value)
    else:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return _clip(_CONTROL.sub(" ", text).strip(), MAX_VALUE_CHARS)


def _field_value(item: Any, name: str, missing: set[str]) -> str:
    if isinstance(item, dict) and name in item:
        return _scalar(item[name])
    missing.add(name)
    return ""


def _render_item(item: Any, *, template: str | None, fields: Sequence[str], missing: set[str]) -> str:
    if template:
        return _PLACEHOLDER.sub(lambda m: _field_value(item, m.group(1), missing), template).strip()
    if fields:
        return FIELD_JOINER.join(v for v in (_field_value(item, f, missing) for f in fields) if v)
    if isinstance(item, dict):
        for key in DEFAULT_ITEM_KEYS:
            if key in item:
                return _scalar(item[key])
    return _scalar(item)


def _bounded(value: Any, default: int, hard: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return min(value, hard)


def render_list(
    items: object,
    *,
    field: str | None = None,
    fields: Sequence[str] | None = None,
    template: str | None = None,
    separator: str | None = None,
    max_items: object = None,
    max_chars: object = None,
) -> RenderResult:
    """Render ``items`` as text. Raises ValueError for something that is not a list or an unusable template."""
    if not isinstance(items, list):
        raise ValueError("`items` must be a list (pass the list result of an earlier task with a $ref).")
    if template is not None and len(template) > MAX_TEMPLATE_CHARS:
        raise ValueError(f"`template` is longer than {MAX_TEMPLATE_CHARS} characters.")
    wanted = [f for f in (fields or ()) if isinstance(f, str) and f] or ([field] if field else [])
    sep = "\n" if separator is None else separator[:MAX_SEPARATOR_CHARS]
    item_limit = _bounded(max_items, DEFAULT_MAX_ITEMS, HARD_MAX_ITEMS)
    char_limit = _bounded(max_chars, DEFAULT_MAX_CHARS, HARD_MAX_CHARS)

    missing: set[str] = set()
    lines: list[str] = []
    used = 0
    cut = False
    for item in items:
        if len(lines) >= item_limit:
            break
        line = _render_item(item, template=template or None, fields=wanted, missing=missing)
        cost = len(line) + (len(sep) if lines else 0)
        if used + cost > char_limit:
            if not lines:  # a single huge line is cut, never dropped whole
                line = _clip(line, char_limit)
                cut = True
                lines.append(line)
                used = len(line)
            break
        lines.append(line)
        used += cost
    dropped = len(items) - len(lines)
    return RenderResult(
        text=sep.join(lines),
        count=len(lines),
        dropped=dropped,
        truncated=dropped > 0 or cut,
        missing_fields=sorted(missing),
    )

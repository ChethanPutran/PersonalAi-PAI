"""Deprecated import path (PAI-BIP-009): the renderer moved to `pai.dataops.render`. Kept for one release; removed in
the next cleanup."""

from pai.dataops.render import (
    DEFAULT_ITEM_KEYS,
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_ITEMS,
    FIELD_JOINER,
    HARD_MAX_CHARS,
    HARD_MAX_ITEMS,
    MAX_SEPARATOR_CHARS,
    MAX_TEMPLATE_CHARS,
    MAX_VALUE_CHARS,
    RenderResult,
    render_list,
)

__all__ = [
    "DEFAULT_ITEM_KEYS",
    "DEFAULT_MAX_CHARS",
    "DEFAULT_MAX_ITEMS",
    "FIELD_JOINER",
    "HARD_MAX_CHARS",
    "HARD_MAX_ITEMS",
    "MAX_SEPARATOR_CHARS",
    "MAX_TEMPLATE_CHARS",
    "MAX_VALUE_CHARS",
    "RenderResult",
    "render_list",
]

"""Fit the results of the steps that ran into the reply prompt's fixed-size block WITHOUT losing whole items.

The block used to be ``json.dumps(results, indent=2)[:800]``: a plain cut. A search that returned five papers kept the
first one and the start of the second, and the reply said "only one was returned". Here every item of a list keeps
a place: the long text fields (abstracts, page text, file contents) are shortened step by step until the whole result
fits; only when even short fields do not fit are trailing list items dropped (and counted, so the reply can say so).
Plain Python, no I/O; the text is still untrusted data and goes through ``PromptGuard`` afterwards like before.
"""
from __future__ import annotations

import json
from typing import Any, Optional

# Longest string kept per field, tried from generous to tiny.
STRING_LADDER = (1500, 600, 300, 160, 100, 60, 40)
# Longest list kept, only tried when even the shortest strings do not fit.
LIST_LADDER = (50, 20, 10, 5, 3, 2, 1)


def _shrink(value: Any, max_str: int, max_list: Optional[int]) -> Any:
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str].rstrip() + "…"
    if isinstance(value, dict):
        return {k: _shrink(v, max_str, max_list) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = list(value)
        kept = items if max_list is None else items[:max_list]
        out = [_shrink(v, max_str, max_list) for v in kept]
        if len(kept) < len(items):
            out.append(f"… +{len(items) - len(kept)} more not shown")
        return out
    return value


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def fit_json(value: Any, max_chars: int) -> str:
    """``value`` as compact JSON of at most ``max_chars`` characters, shortening fields before dropping items."""
    if max_chars <= 0:
        return ""
    text = _dump(value)
    if len(text) <= max_chars:
        return text
    for max_list in (None, *LIST_LADDER):
        for max_str in STRING_LADDER:
            if max_list is not None and max_str != STRING_LADDER[-1]:
                continue                      # dropping items is tried only with the shortest strings
            text = _dump(_shrink(value, max_str, max_list))
            if len(text) <= max_chars:
                return text
    return text[:max_chars]                   # last resort: an oversized single record

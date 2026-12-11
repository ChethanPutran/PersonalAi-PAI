"""Declared output shapes (docs/task-references-design.md, section 24).

A capability may declare the shape of its result (manifest `outputSchema`, built-in `output`), in the same JSON-Schema
subset as a parameter. The planner is shown it (`describe_shape`) and the planner's references are checked against it
(`output_reference_problem`), so a path that cannot exist is rejected while planning, not when the task runs.
A capability that declares nothing is not checked (the old behaviour). Pure: no I/O, no model.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

_MAX_DEPTH = 3
_UNKNOWN = object()


def _children(node: Dict[str, Any], token: str):
    """The schema of `token` inside `node`: a dict, None (nothing declared there: accept) or _UNKNOWN (cannot exist)."""
    kind = node.get("type")
    if kind == "object":
        props = node.get("properties")
        if not isinstance(props, dict) or not props:
            return None
        if token in props:
            return props[token] if isinstance(props[token], dict) else None
        return None if node.get("additionalProperties") is True else _UNKNOWN
    if kind == "array":
        if not token.isdigit():
            return _UNKNOWN
        items = node.get("items")
        return items if isinstance(items, dict) else None
    return _UNKNOWN                                        # a string, number or boolean has nothing inside


def resolve_shape(schema: Optional[Dict[str, Any]], pointer: str) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """(can the path exist?, the schema at that path or None when it is not declared).

    A `*` on an array (section 28) continues into `items` and the result is an array of whatever the rest of the path
    reaches."""
    node: Optional[Dict[str, Any]] = schema if isinstance(schema, dict) else None
    if node is None:
        return True, None
    wild = False
    for raw in (pointer or "").split("/")[1:]:
        token = raw.replace("~1", "/").replace("~0", "~")
        if token == "*" and node.get("type") == "array":
            wild = True
            items = node.get("items")
            if not isinstance(items, dict):
                return True, None
            node = items
            continue
        nxt = _children(node, token)
        if nxt is _UNKNOWN:
            return False, None
        if nxt is None:
            return True, None
        node = nxt
    return True, ({"type": "array", "items": node} if wild else node)


def _compatible(have: Optional[str], want: Optional[str]) -> bool:
    if not have or not want:
        return True
    if want == "number":
        return have in ("number", "integer")
    return have == want


def output_reference_problem(schema: Optional[Dict[str, Any]], pointer: str, want_type: Optional[str] = None) -> Optional[str]:
    """Why `pointer` cannot be read from a result of this declared shape, or why its type does not fit (None = fine)."""
    if not isinstance(schema, dict):
        return None
    exists, node = resolve_shape(schema, pointer)
    if not exists:
        return (f"the result of that task has no {pointer or '/'!r}; its shape is {describe_shape(schema)}")
    have = (node or {}).get("type")
    if not _compatible(have, want_type):
        where = pointer or "the whole result"
        return f"{where} is {have} but the parameter needs {want_type}; nothing is converted automatically"
    return None


def describe_shape(schema: Optional[Dict[str, Any]], depth: int = 0) -> str:
    """A compact one-line form for the planner prompt: `{iso: string, from: {iso: string}}`, `[string]`, `string`."""
    if not isinstance(schema, dict):
        return "any"
    kind = schema.get("type") or "any"
    if kind == "object" and isinstance(schema.get("properties"), dict) and schema["properties"]:
        if depth >= _MAX_DEPTH:
            return "{...}"
        inner = ", ".join(f"{k}: {describe_shape(v, depth + 1)}" for k, v in schema["properties"].items())
        return "{" + inner + "}"
    if kind == "array" and isinstance(schema.get("items"), dict):
        return "[" + (describe_shape(schema["items"], depth + 1) if depth < _MAX_DEPTH else "...") + "]"
    return str(kind)

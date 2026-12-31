"""Declared output shapes (design_docs/01_orchestration/dag_planner/task_references_design.md, section 24).

A capability may declare the shape of its result (manifest `outputSchema`, built-in `output`), in the same JSON-Schema
subset as a parameter. The planner is shown it (`describe_shape`) and the planner's references are checked against it
(`output_reference_problem`), so a path that cannot exist is rejected while planning, not when the task runs.
A capability that declares nothing is not checked (the old behaviour). Pure: no I/O, no model.
"""

from __future__ import annotations

from typing import Any

_MAX_DEPTH = 3
_MAX_SUGGESTIONS = 6
_UNKNOWN = object()


def _children(node: dict[str, Any], token: str) -> Any:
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
    return _UNKNOWN  # a string, number or boolean has nothing inside


def resolve_shape(schema: dict[str, Any] | None, pointer: str) -> tuple[bool, dict[str, Any] | None]:
    """(can the path exist?, the schema at that path or None when it is not declared).

    A `*` on an array (section 28) continues into `items` and the result is an array of whatever the rest of the path
    reaches."""
    node: dict[str, Any] | None = schema if isinstance(schema, dict) else None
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


def _compatible(have: str | None, want: str | None) -> bool:
    if not have or not want:
        return True
    if want == "number":
        return have in ("number", "integer")
    return have == want


def _leaf_paths(node: dict[str, Any] | None, want: str, prefix: str = "", depth: int = 0) -> list[str]:
    """Paths inside `node` whose declared type fits `want` (the first item of a list counts as `/0`), at most 6."""
    out: list[str] = []
    if not isinstance(node, dict) or depth > _MAX_DEPTH:
        return out
    kind = node.get("type")
    if kind == "object" and isinstance(node.get("properties"), dict):
        for key, child in node["properties"].items():
            if isinstance(child, dict) and _compatible(child.get("type"), want):
                out.append(f"{prefix}/{key}")
            else:
                out += _leaf_paths(child if isinstance(child, dict) else None, want, f"{prefix}/{key}", depth + 1)
    elif kind == "array" and isinstance(node.get("items"), dict):
        item = node["items"]
        if _compatible(item.get("type"), want):
            out.append(f"{prefix}/0")
        else:
            out += _leaf_paths(item, want, f"{prefix}/0", depth + 1)
    return out[:_MAX_SUGGESTIONS]


#: fields of a result that report how the call went, never the content a later step would save
_STATUS_FIELDS = frozenset({"ok", "error", "message", "hint", "path"})
#: the field a text result conventionally carries its content in
_TEXT_FIELD = "/text"


def text_paths(schema: dict[str, Any] | None) -> list[str]:
    """Paths of a declared result that hold text content (``/text`` first; status fields such as ``/ok`` or
    ``/message`` left out), at most 6. Empty when the result declares no text."""
    paths = [p for p in _leaf_paths(schema, "string") if p.split("/")[1] not in _STATUS_FIELDS]
    return sorted(paths, key=lambda p: p != _TEXT_FIELD)


def _mismatch_hint(node: dict[str, Any] | None, have: str | None, want: str | None, pointer: str) -> str:
    """What WOULD fit: the same rule as before (nothing is converted), plus the real way to get there."""
    if want == "string" and have == "array":
        names = _leaf_paths(node, "string", pointer.rstrip("/"))
        one = f"; to use one value reference a field of one item, such as {names[0]}" if names else ""
        return (
            " To put a whole list into text, add a text.render_list step over it (items = this list, a template) and "
            f"reference ITS /text{one}."
        )
    if want == "string" and have == "object":
        names = _leaf_paths(node, "string", pointer.rstrip("/"))
        if names:
            return f" Reference one text field of it instead: {', '.join(names)}."
    if want == "string" and have in ("boolean", "integer", "number"):
        return " Do not reference a flag or a number for text: write the text yourself in the plan."
    if have == "string" and want in ("array", "object"):
        return " It is one text, not structured data."
    return ""


def output_reference_problem(schema: dict[str, Any] | None, pointer: str, want_type: str | None = None) -> str | None:
    """Why `pointer` cannot be read from a result of this declared shape, or why its type does not fit (None = fine).

    The text is what the planner reads on its one targeted retry, so it names the paths that DO exist and what fits
    the parameter (the rule is never relaxed: nothing is converted)."""
    if not isinstance(schema, dict):
        return None
    if pointer and any(ch.isspace() for ch in pointer):
        return (
            f"{pointer!r} is not a path: a reference names ONE field of the result, never several joined together. Its "
            f"shape is {describe_shape(schema)}. To save several fields, reference ONE of them, or use one step per field. A maps "
            "position takes the whole result: leave `path` out"
        )
    exists, node = resolve_shape(schema, pointer)
    if not exists:
        # every top-level path, then the ones inside lists whose type fits the parameter (`/containers/0/name`)
        typed = _leaf_paths(schema, want_type) if want_type else []
        fields = ", ".join(dict.fromkeys([*_leaf_paths(schema, ""), *typed])) or "none"
        _, inside = (
            resolve_shape(schema, "/" + pointer.strip("/").split("/")[0]) if pointer.strip("/") else (True, None)
        )
        text_note = (
            f" {pointer.split('/')[1]!r} is a text, so it cannot be indexed or split into fields."
            if (inside or {}).get("type") == "string" and pointer.count("/") > 1
            else ""
        )
        return (
            f"the result of that task has no {pointer or '/'!r}; its shape is {describe_shape(schema)}. "
            f"Fields that exist: {fields}.{text_note} If none of them holds the value, write the value in the plan "
            "(when the goal gives it) or ask the user; do not invent a path"
        )
    have = (node or {}).get("type")
    if not _compatible(have, want_type):
        where = pointer or "the whole result"
        return (
            f"{where} is {have} but the parameter needs {want_type}; nothing is converted automatically."
            + _mismatch_hint(node, have, want_type, pointer)
        )
    return None


def describe_shape(schema: dict[str, Any] | None, depth: int = 0) -> str:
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


def common_shape(shapes: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    """The part of several declared result shapes that ALL of them agree on (None = nothing in common, or one is
    undeclared).

    Several plugins can offer one capability (files.list: a desktop plugin and a server plugin) and each describes its
    own result. Where they agree (same field, same type, recursively) the plan can be checked and the planner shown
    the field; where they differ the field is left out and the object is marked open (`additionalProperties`), so a
    reference into it is not checked while planning and is checked against the real result at run time. Descriptions
    are not compared (the first one is kept); an enum is kept only when identical."""
    typed = [s for s in shapes if isinstance(s, dict)]
    if not typed or len(typed) != len(shapes):
        return None
    return _common(typed)


def _common(shapes: list[dict[str, Any]]) -> dict[str, Any] | None:
    kinds = {s.get("type") for s in shapes}
    if len(kinds) != 1:
        return None
    kind = next(iter(kinds))
    first = shapes[0]
    out: dict[str, Any] = {"type": kind} if kind else {}
    if "description" in first:
        out["description"] = first["description"]
    if kind == "object":
        props_all: list[dict[str, Any]] = [
            s["properties"] if isinstance(s.get("properties"), dict) else {} for s in shapes
        ]
        keys = [k for k in props_all[0] if all(k in p for p in props_all[1:])]
        props: dict[str, Any] = {}
        for key in keys:
            merged = common_shape([p[key] for p in props_all])
            if merged is not None:
                props[key] = merged
        if not props:
            return None
        out["properties"] = props
        dropped = any(set(p) - set(props) for p in props_all)
        if dropped or any(s.get("additionalProperties") is True for s in shapes):
            out["additionalProperties"] = True
        required = [
            r
            for r in (first.get("required") or [])
            if r in props and all(r in (s.get("required") or []) for s in shapes)
        ]
        if required:
            out["required"] = required
        return out
    if kind == "array":
        items = (
            common_shape([s.get("items") for s in shapes])
            if all(isinstance(s.get("items"), dict) for s in shapes)
            else None
        )
        if items is not None:
            out["items"] = items
        return out
    enums = [s.get("enum") for s in shapes]
    if enums[0] is not None and all(e == enums[0] for e in enums):
        out["enum"] = enums[0]
    return out

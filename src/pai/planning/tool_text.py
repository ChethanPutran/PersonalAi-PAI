"""The short form of the tool list in the planner prompt (``orchestration.compact_tool_text``, PAI-ORCH-034 7.7).

The tools are most of the planner prompt, and much of their text says something twice: a default given as a value and
again in words, the same sentence on every ``path``, ``ok`` / ``error`` / ``message`` in every result. This module
writes what a plan needs (purpose, names, types, allowed values, defaults, result fields) and leaves the rest out.

Only the TEXT is shorter: the plan checker uses the full schemas, and a plan it refuses is corrected with the full text
in front of the planner. Pure: no model, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pai.planning.nested_fields import has_fields

# Parameter-schema flag (manifest `askIfUnspecified`, an open JSON-Schema keyword the manifest schema already accepts on a
# parameter; typing it would change the manifest structure and need a new schemaVersion): the user must choose this value
# (which camera lens). Its `default` only applies at run time; at plan time a missing value is a question.
ASK_IF_UNSPECIFIED_KEY = "askIfUnspecified"
#: how to read the list; part of the block itself, so that it is right for every prompt version
LEGEND = (
    "How to read a tool: `name*` = required, `a|b` = one of these (enum), `=x` = the default, a value is text unless a "
    "type is given. A parameter explained once means the same in the tools after it."
)
TOOL_CHARS = 700  # of a tool's description: nearly all are kept whole, it says when and how to use the tool
REQUIRED_CHARS = 170  # of a required parameter's description
OPTIONAL_CHARS = 120  # of an optional parameter's description
MAX_DEPTH = 3  # of a result's shape

#: in nearly every result: whether it worked is judged by the system, never by a later step
_COMMON_RESULT_FIELDS = frozenset({"ok", "error", "message", "hint"})
_TYPES = {"string": "", "integer": "int", "number": "num", "boolean": "bool", "array": "list", "object": "obj"}
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z'`\"])")
_DEFAULT_SAID_AGAIN = re.compile(r"\s*\((?:[Tt]he )?default[^()]*\)|\s*\b[Dd]efault: [^.;]*[.;]?")
_CLAUSE_END = re.compile(r"[,;:(]\s")


def _flat(text: object) -> str:
    return " ".join(str(text or "").split())


def _shorten(text: str, most: int) -> str:
    """Whole sentences of ``text`` up to ``most`` characters; a first sentence longer than that ends at a clause."""
    kept = ""
    for sentence in _SENTENCE_END.split(text):
        if kept and len(kept) + 1 + len(sentence) > most:
            break
        kept = f"{kept} {sentence}".strip()
    if len(kept) <= most:
        return kept.rstrip(".")
    ends = [m.start() for m in _CLAUSE_END.finditer(kept) if m.start() <= most and _balanced(kept[: m.start()])]
    return kept[: ends[-1]].rstrip() if ends else kept.rstrip(".")


def _balanced(text: str) -> bool:
    return text.count("(") == text.count(")") and text.count("'") % 2 == 0 and text.count("`") % 2 == 0


def _tool_description(text: str, *, has_result: bool) -> str:
    """The description's sentences up to ``TOOL_CHARS``; the first one is never cut, it says what the tool is for. What it
    returns is left out when the ``result:`` line says so."""
    first, *rest = _SENTENCE_END.split(text)
    text = " ".join([first, *(s for s in rest if not (has_result and s.startswith("Returns ")))])
    return first.rstrip(".") if len(first) > TOOL_CHARS else _shorten(text, TOOL_CHARS)


def _value(value: object) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def result_shape(schema: object, depth: int = 0) -> str:
    """A result in one line, ``{path, size: int, items: [{name}]}``; a field without a type is text."""
    if not isinstance(schema, dict):
        return "any"
    kind = str(schema.get("type") or "any")
    fields = schema.get("properties")
    if kind == "object" and isinstance(fields, dict) and fields:
        if depth >= MAX_DEPTH:
            return "{...}"
        shown = {k: v for k, v in fields.items() if depth or k not in _COMMON_RESULT_FIELDS}
        shapes = {k: result_shape(v, depth + 1) for k, v in shown.items()}
        return "{" + ", ".join(f"{k}: {s}" if s != "text" else str(k) for k, s in shapes.items()) + "}"
    if kind == "array" and isinstance(schema.get("items"), dict):
        return f"[{result_shape(schema['items'], depth + 1)}]" if depth < MAX_DEPTH else "[...]"
    return _TYPES.get(kind, kind) or "text"


def _parameter(name: str, spec: Mapping[str, Any], *, required: bool, explained: dict[str, str]) -> str:
    default = spec.get("default")
    kind = "|".join(_value(v) for v in spec["enum"]) if spec.get("enum") else _TYPES.get(str(spec.get("type")), "")
    if has_fields(spec):
        kind = result_shape(spec, 1)  # its fields: the plan has to name them (depth 1: `error`, `message` are kept)
    head = name + ("*" if required and default is None else "") + (f" {kind}" if kind else "")
    if default is not None:
        head += f"={_value(default)}" if kind else f" ={_value(default)}"
    asks = bool(spec.get(ASK_IF_UNSPECIFIED_KEY))
    text = _flat(spec.get("description"))
    if not asks:
        if default is not None:  # else the words are the only place that says what happens without it
            text = _DEFAULT_SAID_AGAIN.sub("", text).strip()
        text = _shorten(text, REQUIRED_CHARS if required else OPTIONAL_CHARS)
    if text and explained.get(name) == text:
        text = ""
    elif text:
        explained[name] = text
    notes = ". ".join(part for part in ("ASK the user if not stated" if asks else "", text) if part)
    return f"  {head}: {notes}" if notes else f"  {head}"


def compact_tools(capabilities: Mapping[str, Mapping[str, Any]]) -> str:
    """The tool list of the planner prompt in its short form, in id order (the same tools give the same text)."""
    lines = [LEGEND, ""]
    explained: dict[str, str] = {}  # parameter name -> what was said about it last
    for capability in sorted(capabilities):
        entry = capabilities[capability]
        shape = result_shape(entry["output"]) if isinstance(entry.get("output"), dict) else "{}"
        lines.append(
            f"- {capability}: {_tool_description(_flat(entry.get('description')), has_result=shape != '{}')}".rstrip(
                ": "
            )
        )
        schema = entry.get("parameters")
        fields = schema.get("properties") if isinstance(schema, dict) else None
        required = set(schema.get("required") or []) if isinstance(schema, dict) else set()
        for name, spec in (fields or {}).items():
            if isinstance(spec, dict):
                lines.append(_parameter(name, spec, required=name in required, explained=explained))
        if shape != "{}":
            lines.append(f"  result: {shape}")
    return "\n".join(lines)

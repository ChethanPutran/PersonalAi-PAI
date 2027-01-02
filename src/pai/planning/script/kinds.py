"""What is known about a value before anything runs: text, a number, a list of objects with these fields ...

It comes from the result a tool declares. ``None`` stands for "nothing is known", and nothing is ever refused for that.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from pai.common.extent import TRUNCATED


class KindType(StrEnum):
    """The types the checks tell apart."""

    TEXT = "text"
    WHOLE = "int"
    NUMBER = "number"
    TRUTH = "bool"
    DATETIME = "datetime"
    LIST = "list"
    RECORD = "record"
    DEVICE = "device"


_FROM_JSON = {
    "string": KindType.TEXT,
    "integer": KindType.WHOLE,
    "number": KindType.NUMBER,
    "boolean": KindType.TRUTH,
    "array": KindType.LIST,
    "object": KindType.RECORD,
}
#: Fields every tool result has. A call that failed is an exception in a script, so they say nothing.
NOISE_FIELDS = frozenset({"ok", "error", "message", "hint"})
#: Known to the checks and not told to the model: PAI itself looks whether a list was cut. On every line of the tool list it
#: was noise enough that a model overlooked the right tool (ISS-0552).
_UNTOLD_FIELDS = frozenset({TRUNCATED})


@dataclass(frozen=True, slots=True)
class Kind:
    """What is known about one value."""

    type: KindType
    fields: Mapping[str, Kind | None] = field(default_factory=dict)  # of a record; empty: not known
    item: Kind | None = None  # of a list
    choices: tuple[str, ...] = ()  # the only values this text can have
    use_instead: str = ""  # free text that looks like a state: the field to compare instead
    note: str = ""  # shown in the tool list, for example the unit
    device: str = ""  # the script name of the device a file is on
    first_part_of_file: bool = False  # the text may be cut, so nothing can be counted in it
    from_script: bool = False  # text the script made itself

    def on(self, device: str) -> Kind:
        """The same kind, with its files on ``device``."""
        return replace(
            self,
            device=device,
            item=self.item.on(device) if self.item else None,
            fields={name: kind.on(device) if kind else None for name, kind in self.fields.items()},
        )


TEXT = Kind(KindType.TEXT)
MADE_TEXT = Kind(KindType.TEXT, from_script=True)
WHOLE = Kind(KindType.WHOLE)
NUMBER = Kind(KindType.NUMBER)
DATETIME = Kind(KindType.DATETIME)


def kind_of_schema(schema: Mapping[str, Any] | None) -> Kind | None:
    """The kind of a value with this JSON schema, ``None`` when the schema does not say."""
    if not isinstance(schema, Mapping):
        return None
    declared = schema.get("type")
    if isinstance(declared, list):  # ["string", "null"]
        declared = next((name for name in declared if name != "null"), None)
    kind = _FROM_JSON.get(declared) if isinstance(declared, str) else None
    if kind is None:
        return None
    properties = schema.get("properties")
    choices = schema.get("enum") or ()
    return Kind(
        kind,
        fields={
            str(name): kind_of_schema(part)
            for name, part in (properties if isinstance(properties, Mapping) else {}).items()
            if name not in NOISE_FIELDS
        },
        item=kind_of_schema(schema.get("items")) if kind is KindType.LIST else None,
        choices=tuple(str(choice) for choice in choices) if kind is KindType.TEXT else (),
    )


def schema_at(schema: Mapping[str, Any] | None, path: str) -> Mapping[str, Any] | None:
    """The part of a result's schema at a path such as ``/items``, ``None`` when the schema does not have it."""
    found: Any = schema
    for name in filter(None, path.split("/")):
        properties = found.get("properties") if isinstance(found, Mapping) else None
        found = properties.get(name) if isinstance(properties, Mapping) else None
    return found if isinstance(found, Mapping) else None


def merged(first: Kind | None, second: Kind | None) -> Kind | None:
    """What is known about a value that is one of two."""
    return first if first == second else None


def describe(kind: Kind | None, *, depth: int = 0) -> str:
    """The kind in the words of the tool list: ``list of {name, size: int (bytes)}``."""
    if kind is None:
        return ""
    if kind.type is KindType.LIST:
        return f"list of {describe(kind.item, depth=depth) or 'values'}"
    if kind.type is KindType.RECORD:
        if not kind.fields or depth >= _MAX_DEPTH:
            return "object"
        told = ((name, part) for name, part in kind.fields.items() if name not in _UNTOLD_FIELDS)
        return "{" + ", ".join(_field(name, part, depth + 1) for name, part in told) + "}"
    return kind.type.value


_MAX_DEPTH = 3


def _field(name: str, kind: Kind | None, depth: int) -> str:
    if kind is None:
        return name
    note = f" ({'|'.join(kind.choices) or kind.note})" if kind.choices or kind.note else ""
    if kind.type is KindType.TEXT:
        return f"{name}{note}"
    if kind.type is KindType.LIST and kind.item is not None and kind.item.type is KindType.RECORD and kind.item.fields:
        return f"{name}[]{describe(kind.item, depth=depth)}" if depth < _MAX_DEPTH else f"{name}[]"
    if kind.type is KindType.LIST:
        return f"{name}[]{note}"
    if kind.type is KindType.RECORD:
        return f"{name}{describe(kind, depth=depth)}" if kind.fields and depth < _MAX_DEPTH else name
    return f"{name}: {kind.type.value}{note}"

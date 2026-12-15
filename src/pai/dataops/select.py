"""Pure selection behind ``data.select``: filter, sort and cut a list from an earlier task by FIXED operations.

Why it exists: "the newest", "the biggest", "the one that exited" need an item picked out of a result, and a plan
cannot express that unless the producing capability happens to have sort/limit parameters (design PAI-ORCH-034, C1).
The plan names a field, one operator from a closed set and a literal (ADR-0003: no planner-written logic, no
expressions, no OR, no nesting). Values are compared by type: numbers as numbers, ISO-8601 timestamps as times, other
text without case. A value that cannot be compared (missing field, a number against a word) is never guessed: the
item is left out and counted in ``skipped``. The items are returned as they were (selection never rewrites a value).
"""

from __future__ import annotations

import fnmatch
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

SELECT_ID = "data.select"
MAX_CLAUSES = 4
MAX_FIRST = 50
DEFAULT_FIRST = MAX_FIRST
MAX_ITEMS_IN = 5_000  # a longer list is refused (the producer should filter first)
MAX_LITERAL_CHARS = 200
FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_NUMBER = re.compile(r"^\s*-?\d+(\.\d+)?\s*$")
_ISO_START = re.compile(r"^\d{4}-\d{2}-\d{2}")


class SelectOp(StrEnum):
    """The only comparisons a plan may ask for."""

    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GE = "ge"
    LT = "lt"
    LE = "le"
    CONTAINS = "contains"
    STARTSWITH = "startswith"
    ENDSWITH = "endswith"
    MATCHES_GLOB = "matches_glob"


class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


_ORDERING = {SelectOp.GT, SelectOp.GE, SelectOp.LT, SelectOp.LE}
_TEXT_ONLY = {SelectOp.CONTAINS, SelectOp.STARTSWITH, SelectOp.ENDSWITH, SelectOp.MATCHES_GLOB}


class SelectResult(BaseModel):
    """What ``data.select`` returns (mirrored by OUTPUT in builtins.py)."""

    items: list[Any] = Field(description="the selected items, unchanged, in the order asked for")
    count: int = Field(description="items returned")
    matched: int = Field(description="items that matched before `first` cut the list")
    first: Any = Field(default=None, description="the first selected item, or null when nothing matched")
    skipped: int = Field(description="items left out because a value could not be compared")


class _Clause(BaseModel):
    field: str | None
    op: SelectOp
    value: str | int | float | bool


class _UncomparableError(ValueError):
    """A value that cannot be compared with the literal (the item is skipped and counted)."""


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and _NUMBER.match(value):
        return float(value)
    return None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or not _ISO_START.match(value.strip()):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)  # a time without a zone is UTC


def _text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return value
    raise _UncomparableError


def _pick(item: object, field: str | None) -> object:
    if field is None:
        return item
    if isinstance(item, dict) and field in item:
        return item[field]
    raise _UncomparableError


def _ordered(have: object, want: object) -> tuple[Any, Any]:
    """The two values in one comparable kind (numbers, then times); anything else cannot be ordered."""
    a, b = _number(have), _number(want)
    if a is not None and b is not None:
        return a, b
    ta, tb = _time(have), _time(want)
    if ta is not None and tb is not None:
        return ta, tb
    raise _UncomparableError


def _matches(item: object, clause: _Clause) -> bool:
    have = _pick(item, clause.field)
    if have is None or isinstance(have, dict | list):
        raise _UncomparableError
    want = clause.value
    if clause.op in _ORDERING:
        a, b = _ordered(have, want)
        if clause.op is SelectOp.GT:
            return bool(a > b)
        if clause.op is SelectOp.GE:
            return bool(a >= b)
        if clause.op is SelectOp.LT:
            return bool(a < b)
        return bool(a <= b)
    if clause.op in (SelectOp.EQ, SelectOp.NE):
        try:
            a, b = _ordered(have, want)
            same = a == b
        except _UncomparableError:
            same = _text(have).casefold() == _text(want).casefold()
        return same if clause.op is SelectOp.EQ else not same
    text, needle = _text(have).casefold(), _text(want).casefold()
    if clause.op is SelectOp.CONTAINS:
        return needle in text
    if clause.op is SelectOp.STARTSWITH:
        return text.startswith(needle)
    if clause.op is SelectOp.ENDSWITH:
        return text.endswith(needle)
    return fnmatch.fnmatchcase(text, needle)  # both casefolded: a glob that ignores case


def _sort_key_kind(values: list[object]) -> str:
    if all(_number(v) is not None for v in values):
        return "number"
    if all(_time(v) is not None for v in values):
        return "time"
    return "text"


def _key(value: object, kind: str) -> Any:
    if kind == "number":
        return _number(value)
    if kind == "time":
        return _time(value)
    return _text(value).casefold()


def parse_clauses(where: object) -> list[_Clause]:
    """The `where` list as checked clauses. Raises ValueError with a message the planner can act on."""
    if where is None:
        return []
    if not isinstance(where, list):
        raise ValueError('`where` is a list of {"field": ..., "op": ..., "value": ...} clauses.')
    if len(where) > MAX_CLAUSES:
        raise ValueError(f"`where` has at most {MAX_CLAUSES} clauses (they are all required: AND).")
    out: list[_Clause] = []
    for raw in where:
        if not isinstance(raw, dict) or set(raw) - {"field", "op", "value"}:
            raise ValueError('each `where` clause is exactly {"field": <name>, "op": <operator>, "value": <literal>}.')
        field = raw.get("field")
        if field is not None and (not isinstance(field, str) or not FIELD_NAME.match(field)):
            raise ValueError(f"`field` {field!r} must be a plain top-level field name such as status or size.")
        op = raw.get("op")
        if op not in {o.value for o in SelectOp}:
            raise ValueError(f"`op` {op!r} is not one of {', '.join(o.value for o in SelectOp)}.")
        value = raw.get("value")
        if isinstance(value, dict | list) or value is None:
            raise ValueError("`value` is one literal (text, number or true/false) written in the plan.")
        if isinstance(value, str) and len(value) > MAX_LITERAL_CHARS:
            raise ValueError(f"`value` is longer than {MAX_LITERAL_CHARS} characters.")
        if SelectOp(op) in _TEXT_ONLY and not isinstance(value, str):
            raise ValueError(f"`op` {op} compares text, so `value` must be text.")
        out.append(_Clause(field=field, op=SelectOp(op), value=value))
    return out


def select_items(
    items: object,
    *,
    where: object = None,
    sort_by: object = None,
    order: object = None,
    first: object = None,
) -> SelectResult:
    """Select from `items`. Raises ValueError for a request that is not well formed (never for odd data)."""
    if not isinstance(items, list):
        raise ValueError(
            '`items` must be a list: pass the list result of an earlier task with a $ref, e.g. {"$ref": {"task": '
            '"task_1", "path": "/items"}}.'
        )
    if len(items) > MAX_ITEMS_IN:
        raise ValueError(f"`items` has {len(items)} entries; at most {MAX_ITEMS_IN} (filter at the source first).")
    clauses = parse_clauses(where)
    if sort_by is not None and (not isinstance(sort_by, str) or not FIELD_NAME.match(sort_by)):
        raise ValueError(f"`sort_by` {sort_by!r} must be a plain top-level field name such as modified or size.")
    if order is not None and order not in {o.value for o in SortOrder}:
        raise ValueError("`order` is asc or desc.")
    if first is not None and (isinstance(first, bool) or not isinstance(first, int) or not 1 <= first <= MAX_FIRST):
        raise ValueError(f"`first` is a whole number from 1 to {MAX_FIRST}.")
    limit = first if isinstance(first, int) else DEFAULT_FIRST

    kept: list[Any] = []
    skipped = 0
    for item in items:
        try:
            if all(_matches(item, c) for c in clauses):
                kept.append(item)
        except _UncomparableError:
            skipped += 1

    if sort_by is not None or order is not None:
        field = sort_by if isinstance(sort_by, str) else None
        sortable: list[tuple[object, Any]] = []
        for item in kept:
            try:
                value = _pick(item, field)
            except _UncomparableError:
                skipped += 1
                continue
            if value is None or isinstance(value, dict | list):
                skipped += 1
                continue
            sortable.append((value, item))
        kind = _sort_key_kind([v for v, _ in sortable])
        sortable.sort(key=lambda pair: _key(pair[0], kind), reverse=order == SortOrder.DESC)
        kept = [item for _, item in sortable]

    chosen = kept[:limit]
    return SelectResult(
        items=chosen,
        count=len(chosen),
        matched=len(kept),
        first=chosen[0] if chosen else None,
        skipped=skipped,
    )

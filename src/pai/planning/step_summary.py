"""One short line saying what a finished step produced, for the chat's activity feed ("12 entries", "wrote 2.1 KB").

The line is built in code from the SHAPE of the step's output: list sizes, counts, effect flags, the length of a text.
It never carries the output's own text (file names, page text, a device's message): that is untrusted data and the
user's content, and it belongs in the reply, not in a status line. Field names appear only when they look like plain
identifiers, so a plugin cannot put text in the feed through a key either.

The field lists are the outcome check's (`pai.orchestration.outcome_check`), so "nothing found" here and ``done_empty``
there read the same fields. Design: ``design_docs/13_frontend/activity_feed.md`` (PAI-FE-014).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, TypeGuard

from pai.orchestration.outcome_check import (
    CONTENT_TEXT_FIELDS,
    EFFECT_COUNT_FIELDS,
    EFFECT_FLAG_FIELDS,
    LABEL_LIST_FIELDS,
    NOTE_COUNT_FIELDS,
    NOTE_FLAG_FIELDS,
    NOTE_LIST_FIELDS,
)
from pai.planning.foreach import is_fan_out_result

NOTHING_FOUND = "nothing found"
REPORTED_FAILURE = "reported it did not work"
DONE_BEFORE = "already done"  # its result is used again
MAX_SUMMARY_CHARS = 60

# A field name shown to the user must be a plain lower-case identifier; anything else is called "items".
_PLAIN_FIELD = re.compile(r"[a-z][a-z_]{0,23}")
_GENERIC_LIST_LABEL = "items"
# Bookkeeping lists that are not the step's result.
_NOT_RESULT_LISTS = frozenset({*NOTE_COUNT_FIELDS, *NOTE_LIST_FIELDS, "errors", "warnings", "providers_tried", "sources"})
_BYTE_UNITS = ("B", "KB", "MB", "GB")
_BYTE_STEP = 1024


def _unwrap(output: Any) -> Any:
    """A device answers ``{"ok": true, "data": {...}}``: describe the inside (as the outcome check does)."""
    if isinstance(output, Mapping) and "ok" in output and isinstance(output.get("data"), Mapping):
        return output["data"]
    return output


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _plural(n: int, label: str) -> str:
    """``1 entry`` / ``3 entries``; the label is a list field's name, already plural."""
    if n != 1:
        return f"{n} {label}"
    if label.endswith("ies"):
        return f"1 {label[:-3]}y"
    if label.endswith("ses") or label.endswith("xes"):
        return f"1 {label[:-2]}"
    if label.endswith("s") and not label.endswith("ss"):
        return f"1 {label[:-1]}"
    return f"1 {label}"


def _label(field: str) -> str:
    return field.replace("_", " ") if _PLAIN_FIELD.fullmatch(field) else _GENERIC_LIST_LABEL


def _size(n: float) -> str:
    unit = 0
    while n >= _BYTE_STEP and unit < len(_BYTE_UNITS) - 1:
        n /= _BYTE_STEP
        unit += 1
    return f"{int(n)} {_BYTE_UNITS[unit]}" if unit == 0 else f"{n:.1f} {_BYTE_UNITS[unit]}"


def _text(value: str) -> str:
    if not value.strip():
        return NOTHING_FOUND
    lines = value.strip().count("\n") + 1
    return _plural(lines, "lines") if lines > 1 else _plural(len(value.strip()), "characters")


def _effect(output: Mapping[str, Any]) -> str | None:
    for field in EFFECT_COUNT_FIELDS:
        value = output.get(field)
        if _is_int(value):
            if value <= 0:
                return "nothing written" if field != "notes_changed" else "no note changed"
            if field == "bytes_written":
                return f"wrote {_size(value)}"
            return f"changed {_plural(value, 'notes')}" if field == "notes_changed" else f"wrote {value}"
    for field in EFFECT_FLAG_FIELDS:
        value = output.get(field)
        if isinstance(value, bool):
            return field if value else f"not {field}"
    return None


def _mapping(output: Mapping[str, Any]) -> str | None:
    effect = _effect(output)
    if effect is not None:
        return effect
    has_text = any(isinstance(output.get(field), str) for field in CONTENT_TEXT_FIELDS)
    passed_over = _NOT_RESULT_LISTS.union(LABEL_LIST_FIELDS if has_text else ())  # a note without tags is not empty
    for field, value in output.items():
        if isinstance(value, list) and str(field) not in passed_over and not str(field).startswith("_"):
            if not value:
                return NOTHING_FOUND
            matched = output.get("matched")
            line = _plural(len(value), _label(str(field)))
            return f"{line} of {matched}" if _is_int(matched) and matched > len(value) else line
    for field in CONTENT_TEXT_FIELDS:
        value = output.get(field)
        if isinstance(value, str):
            return _text(value)
    return None


def _times(rounds: Mapping[str, Any]) -> str | None:
    """Of a step that ran once per item: ``3 times``, ``2 of 3 times, 1 failed``."""
    count, ok, failed = rounds["count"], rounds["ok"], rounds["failed"]
    if not (_is_int(count) and _is_int(ok) and _is_int(failed)):
        return None
    times = "once" if count == 1 else f"{count} times"
    return f"{ok} of {times}, {failed} failed" if failed and count > 1 else times


def summarize_output(output: Any) -> str | None:
    """The activity-feed line for a step that finished successfully, or None when the output says nothing countable.

    >>> summarize_output({"entries": ["a", "b"]})
    '2 entries'
    >>> summarize_output({"ok": True, "data": {"bytes_written": 2150}})
    'wrote 2.1 KB'
    """
    if isinstance(output, Mapping) and output.get("ok") is False:
        return REPORTED_FAILURE
    if is_fan_out_result(output):
        return _times(output)
    inner = _unwrap(output)
    if isinstance(inner, Mapping) and inner.get("ok") is False:
        return REPORTED_FAILURE
    if isinstance(inner, list):
        line: str | None = _plural(len(inner), _GENERIC_LIST_LABEL) if inner else NOTHING_FOUND
    elif isinstance(inner, str):
        line = _text(inner)
    elif isinstance(inner, Mapping):
        line = _mapping(inner)
    else:
        line = None
    if line is None:
        return None
    if isinstance(inner, Mapping) and any(inner.get(f) is True for f in NOTE_FLAG_FIELDS):
        line += " (cut short)"
    return line[:MAX_SUMMARY_CHARS]

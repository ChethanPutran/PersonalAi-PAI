"""What a script sees of the steps that ended: their results in the shape the prompt promised (PAI-ORCH-044, 4.2)."""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, NamedTuple

from pai.common.extent import part_of
from pai.planning.references import RefError, resolve_in_output
from pai.planning.script.language import READ_MODE
from pai.planning.script.models import CallKey, Missing, MissingReason, ToolCall
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.shell_names import ResultView, ViewKind
from pai.planning.script.table import ScriptTable

#: What ``except ToolError as e`` sees of an error, at most.
_MAX_MESSAGE = 300
_UNEXPECTED = "it gave a result of another shape than expected"


class RunHost:
    """The names of a script and the results that are there."""

    def __init__(self, table: ScriptTable, outcomes: Mapping[str, StepOutcome] | None = None) -> None:
        """``outcomes`` by the id of the step; empty before anything ran."""
        self._table = table
        self._outcomes = outcomes or {}
        self.is_tool = table.is_tool
        self.opens_files = table.opens_files
        self.is_namespace = table.is_namespace
        self.parameters = table.parameters
        self.constant = table.constant
        self.may_be_variable = table.may_be_variable
        self.hint = table.hint

    def result(self, key: CallKey, call: ToolCall) -> Any:  # Any: plain data with datetimes, or ``Missing``
        """The result of one call as the script sees it."""
        outcome = self._outcomes.get(key.site)
        if outcome is None:
            return Missing(reason=MissingReason.PENDING, source=key)
        output, error = outcome.output, outcome.error
        if outcome.rounds is not None:
            made = outcome.round(key.round)
            output = made.output if made is not None else None
            error = error or "this round was not made" if made is None else None if made.ok else made.error or "failed"
        if error is not None:
            return Missing(reason=MissingReason.FAILED, source=key, message=error[:_MAX_MESSAGE])
        if call.arguments.get("mode", READ_MODE) != READ_MODE and call.tool.endswith(".open"):
            return None
        try:
            return seen(self._table.tools[call.tool].view, output)
        except (RefError, ValueError, OverflowError, OSError):
            return Missing(reason=MissingReason.FAILED, source=key, message=_UNEXPECTED)


def seen(view: ResultView, output: Any) -> Any:  # Any: JSON in, plain data with datetimes out
    """``output`` as a script sees it.

    Raises ``RefError`` or ``ValueError`` when it does not have the shape the view was written for."""
    if view.kind is ViewKind.NOTHING:
        return None
    total = _field(output, view.total_at)
    found = resolve_in_output(output, view.path) if total is None else total
    if view.kind is ViewKind.VALUE:
        note = _field(output, view.note_at)
        return f"{found}\n{note}" if note else found
    if view.kind is ViewKind.RECORD:
        return _record(view, found, None) if view.fields or view.times else found
    if not isinstance(found, list):
        raise ValueError("not a list")
    folder = resolve_in_output(output, "/path") if view.full_path else None
    return [_record(view, row, folder) for row in found]


def is_cut(view: ResultView, output: Any) -> bool:  # Any: what the capability returned
    """Whether the capability returned only a part, without having been told how much to return."""
    if _field(output, view.total_at) is not None:
        return _field(output, "complete") is False
    if part_of(output) is not None or _field(output, view.cut_at):
        return True
    read = read_of_file(view, output)
    return read is not None and view.at_most <= read.returned < read.whole


class ReadOfFile(NamedTuple):
    """How much of a file was read, in bytes."""

    returned: int
    whole: int


def read_of_file(view: ResultView, output: Any) -> ReadOfFile | None:  # Any: what the capability returned
    """How much of a file was read, ``None`` for any other result and when the plugin does not say."""
    if not view.at_most:
        return None
    returned, whole = _field(output, "returned_bytes"), _field(output, "size")
    return ReadOfFile(returned, whole) if isinstance(returned, int) and isinstance(whole, int) else None


def _field(output: Any, name: str) -> Any:  # Any: JSON of a capability
    """A field of a result, ``None`` when it has none of that name."""
    if not name:
        return None
    try:
        return resolve_in_output(output, f"/{name}")
    except RefError:
        return None


def _record(view: ResultView, row: Any, folder: Any) -> dict[str, Any]:  # Any: JSON of a capability
    if not isinstance(row, Mapping):
        raise ValueError("not a record")
    record = {name: row.get(name) for name in view.fields} if view.fields else dict(row)
    for name in view.times:
        record[name] = _time(record.get(name))
    if view.full_path:
        record["path"] = _path_in(folder, row.get("name"))
    return record


def _path_in(folder: Any, name: Any) -> str:  # Any: JSON of a capability
    """A listed name as a whole path. A name never leads out of the folder that was listed."""
    if not isinstance(folder, str) or not isinstance(name, str) or not name:
        raise ValueError("a listing without a folder or a name")
    path = posixpath.normpath(posixpath.join(folder, name))
    if path != folder.rstrip("/") and not path.startswith(f"{folder.rstrip('/')}/"):
        raise ValueError("a listed name outside its folder")
    return path


def _time(value: Any) -> datetime | None:  # Any: ISO text, or seconds since 1970
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    return datetime.fromisoformat(value) if isinstance(value, str) and value else None

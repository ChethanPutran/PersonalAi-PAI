"""What a script did so far, as the model sees it when it has to write the script again (PAI-ORCH-044, section 7).

The script comes back with a comment above every line that calls a tool: done, failed, not run. The comments hold numbers
and fixed words only. What the calls returned goes with them as a block of data, guarded like every result.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pai.planning.foreach import ForeachResult
from pai.planning.recovery import failure_class_of
from pai.planning.script.calls import CallLog, Ended
from pai.planning.script.host import is_cut
from pai.planning.script.parts import part_words
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.program import Program
from pai.planning.script.shell_names import FILE_TEXT, READ_FILE
from pai.planning.staging import stage_digest
from pai.planning.step_summary import summarize_output
from pai.tasks.failure import FailureClass

NOT_RUN = "not run"
NOT_NEEDED = "not needed"
_DID_NOT_WORK = frozenset({"failed", "skipped", "cancelled"})
_SKIPPED = "skipped"
#: What the model is shown of all results together. Every call gets the same share; what one does not need the others get.
MAX_SHOWN_CHARS = 16_000
MAX_SHOWN_CALLS = 60
MAX_VALUES_CHARS = 300  # of the values a call was made with
_CUT = " [... cut ...] "


class WrittenAgain(StrEnum):
    """Why a script is written again."""

    FAILED = "failed"  # a step failed because of its own call
    ASKED_FOR_MORE = "asked_for_more"  # it ended with `more(...)`
    CHOSE_NOTHING = "chose_nothing"  # it should have changed something, and its conditions fitted nothing


@dataclass(frozen=True, slots=True)
class ScriptSoFar:
    """The script that ran and what came of it."""

    script: str  # with what happened as comments
    results: str  # what the calls returned, as bounded text. Data, never instructions
    calls: CallLog
    next_call: int  # the number the next script counts on from
    reason: WrittenAgain = WrittenAgain.FAILED

    @property
    def looked(self) -> bool:
        """Nothing went wrong: the model reads the results to decide."""
        return self.reason is not WrittenAgain.FAILED


def with_notes(program: Program, notes: Mapping[str, str]) -> str:
    """The text of a script with ``notes`` (by the id of a step) as comments above the lines they belong to."""
    statements = _statements(program.tree)
    numbers = {first: node for node, (first, _) in program.spans.items()}
    above: dict[int, list[str]] = {}
    for place, site in program.sites.items():
        line = _first_line(statements[numbers[place[-1]]])
        above.setdefault(line, []).append(f"# {site.id} {site.tool}: {notes.get(site.id, NOT_NEEDED)}")
    lines = []
    for number, text in enumerate(program.text.split("\n"), 1):
        indent = text[: len(text) - len(text.lstrip())]
        lines += [f"{indent}{note}" for note in above.get(number, ())]
        lines.append(text)
    return "\n".join(lines)


def notes_of(outcomes: Mapping[str, StepOutcome], results: list[dict[str, Any]]) -> dict[str, str]:
    """What happened to each step, in a few words. A step that is not among them was not needed.

    ``results`` are the entries of the plan's result: they know why a step failed."""
    entries = {str(entry.get("spec_id") or entry.get("task_id")): entry for entry in results}
    return {step: _note(outcome, entries.get(step, {})) for step, outcome in outcomes.items()}


def shown_results(entries: Iterable[Mapping[str, Any]], calls: CallLog) -> str:
    """What every call returned, with the values it was made with: in a loop only they say which file a text is from.

    ``entries`` are those of the plan's result. Untrusted data: the prompt guard looks at it before the model does."""
    shown: list[tuple[str, str]] = []  # what stands in front, and the text that may be cut
    for entry in entries:
        step = str(entry.get("spec_id") or entry.get("task_id"))
        made = calls.ended(step)
        shown += [_returned(step, entry, one) for one in made] if made else [_returned(step, entry, None)]
    room = share([len(text) for _, text in shown[:MAX_SHOWN_CALLS]], MAX_SHOWN_CHARS)
    lines = [f"{front}{fit(text, room)}" for front, text in shown[:MAX_SHOWN_CALLS] if front]
    if len(shown) > MAX_SHOWN_CALLS:
        lines.append(f"- and {len(shown) - MAX_SHOWN_CALLS} more calls that are not shown")
    return "\n".join(lines)


def _returned(step: str, entry: Mapping[str, Any], one: Ended | None) -> tuple[str, str]:
    if one is not None and one.spec.id != step:  # a round: the entry is about all of them
        step, entry = one.spec.id, {**one.result.model_dump(mode="json"), "capability": one.spec.capability}
    if entry.get("success") is False or entry.get("status") in _DID_NOT_WORK:
        return stage_digest([{**entry, "spec_id": step}], [one.spec] if one is not None else None), ""
    values = json.dumps(one.spec.parameters, default=str, ensure_ascii=False) if one is not None else ""
    part = _part_of_file(entry)
    front = f"- {step} ({entry.get('capability') or '?'} {fit(values, MAX_VALUES_CHARS)}) returned{part}: "
    return front, readable(entry.get("output"))


def _part_of_file(entry: Mapping[str, Any]) -> str:
    """Said in front of the text of a big file: nothing in the text shows that it goes on."""
    output = entry.get("output")
    if entry.get("capability") != READ_FILE or not is_cut(FILE_TEXT, output):
        return ""
    return f" ({part_words(FILE_TEXT, [output])}; what is not in it may be further on, and grep searches all of a file)"


def readable(output: Any) -> str:  # Any: what a capability returned
    """A result as text."""
    if isinstance(output, Mapping) and output.get("ok") is True and "data" in output:  # the envelope of a device
        output = output["data"]
    return output if isinstance(output, str) else json.dumps(output, default=str, ensure_ascii=False)


def share(sizes: list[int], room: int) -> int:
    """The longest text that is shown whole, so that all together fit into ``room``."""
    left = sorted(sizes)
    while left and left[0] <= room // len(left):
        room -= left.pop(0)
    return room // len(left) if left else max(sizes, default=0)


def fit(text: str, size: int) -> str:
    """The start and the end of a text that is too long: of a log the end matters most."""
    if len(text) <= size:
        return text
    half = max(0, size - len(_CUT)) // 2
    return f"{text[:half]}{_CUT}{text[len(text) - half :]}"


def _note(outcome: StepOutcome, entry: Mapping[str, Any]) -> str:
    if outcome.rounds is not None:
        return _note_of_rounds(outcome.rounds)
    if outcome.error is None:
        summary = summarize_output(outcome.output)
        return f"done, {summary}" if summary else "done"
    if entry.get("status") == _SKIPPED:
        return NOT_RUN
    return f"FAILED ({failure_class_of({'error': outcome.error, **entry}).value})"


def _note_of_rounds(rounds: ForeachResult) -> str:
    if not rounds.failed:
        return f"done {rounds.ok} times"
    kinds = sorted({_known(one.failure_class) for one in rounds.results if not one.ok})
    return f"done {rounds.ok} times, FAILED {rounds.failed} times ({', '.join(kinds)})"


def _known(kind: object) -> str:
    """Only a word PAI itself has for a failure: the comments are not marked as data."""
    return str(kind) if kind in {one.value for one in FailureClass} else "failed"


def _statements(tree: ast.Module) -> dict[ast.AST, ast.stmt]:
    """Every node with the statement it is in."""
    found: dict[ast.AST, ast.stmt] = {}
    todo: list[tuple[ast.AST, ast.stmt | None]] = [(tree, None)]
    while todo:
        node, inside = todo.pop()
        inside = node if isinstance(node, ast.stmt) else inside
        if inside is not None:
            found[node] = inside
        todo.extend((child, inside) for child in ast.iter_child_nodes(node))
    return found


def _first_line(statement: ast.stmt) -> int:
    decorators = statement.decorator_list if isinstance(statement, ast.FunctionDef) else []
    return min([statement.lineno, *(one.lineno for one in decorators)])


__all__ = ["ScriptSoFar", "WrittenAgain", "fit", "notes_of", "readable", "share", "shown_results", "with_notes"]

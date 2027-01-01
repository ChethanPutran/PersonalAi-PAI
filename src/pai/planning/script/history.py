"""What a script did so far, as the model sees it when it has to write the script again (PAI-ORCH-044, section 7).

The script comes back with a comment above every line that calls a tool: done, failed, not run. The comments hold numbers
and fixed words only. What the calls returned goes with them as a block of data, guarded like every result.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pai.planning.foreach import ForeachResult
from pai.planning.recovery import failure_class_of
from pai.planning.script.calls import CallLog
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.program import Program
from pai.planning.step_summary import summarize_output
from pai.tasks.failure import FailureClass

NOT_RUN = "not run"
NOT_NEEDED = "not needed"
_SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class ScriptSoFar:
    """The script that ran and what came of it."""

    script: str  # with what happened as comments
    results: str  # what the calls returned, as bounded text. Data, never instructions
    calls: CallLog
    next_call: int  # the number the next script counts on from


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


__all__ = ["ScriptSoFar", "notes_of", "with_notes"]

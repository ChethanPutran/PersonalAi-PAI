"""What a trace keeps of a script, so that a viewer can show it like a debugger (PAI-OBS-014, section 4.1).

The ids of the calls are the ids of the steps, so the spans of the scheduler say which of them runs. Only the scheduler
writes this, for people to look at: nothing in PAI reads it back.
"""

from __future__ import annotations

import ast

from pydantic import BaseModel, ConfigDict, Field

from pai.planning.script.program import Program


class CallPlace(BaseModel):
    """Where a tool call stands in the script. Lines count from 1, columns from 0 in characters, the end left out."""

    model_config = ConfigDict(frozen=True)

    id: str
    tool: str
    line: int
    last_line: int = Field(description="Where the call ends, when it is written over several lines")
    name: str = Field(description="The name as it is written")
    column: int
    end_column: int
    earlier: str | None = Field(default=None, description="The result of an earlier plan that it stands for")


class ScriptView(BaseModel):
    """The text of a script and its calls."""

    model_config = ConfigDict(frozen=True)

    lines: tuple[str, ...]  # one by one: a trace cuts long texts
    calls: tuple[CallPlace, ...]


def script_view(program: Program) -> ScriptView:
    """The script of a plan for its trace."""
    nodes = {first: node for node, (first, _) in program.spans.items()}
    lines = program.text.split("\n")
    calls = []
    for place, site in program.sites.items():
        node = nodes[place[-1]]
        if not isinstance(node, ast.Call):  # cannot be: a place is a call
            continue
        name = node.func
        line = lines[name.lineno - 1]
        start = _character(line, name.col_offset)
        end = _character(line, name.end_col_offset or 0) if name.end_lineno == name.lineno else len(line)
        calls.append(
            CallPlace(
                id=site.id,
                tool=site.tool,
                line=name.lineno,
                last_line=node.end_lineno or name.lineno,
                name=line[start:end],
                column=start,
                end_column=end,
                earlier=program.given.get(site.id),
            )
        )
    return ScriptView(lines=tuple(lines), calls=tuple(calls))


def _character(line: str, column: int) -> int:
    """``ast`` counts the bytes of a line."""
    return len(line.encode()[:column].decode(errors="ignore"))

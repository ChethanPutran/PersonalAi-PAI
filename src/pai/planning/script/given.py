"""What the steps before a worded step of a skill returned, for the script of that step (PAI-ORCH-044, section 7).

Every result gets a name, ``step1``, and the script reads it like the result of a call of its own: PAI puts one line above
it, ``step1 = server.ls()``, whose calls are never made. So everything that holds for results holds here as well: a path
has to be one a listing returned, and a text of someone else makes the step ask again. The model also reads the results, as
a block of data.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.planning.foreach import ForeachResult, is_fan_out_result
from pai.planning.references import RefError
from pai.planning.script.catalogue import ScriptCatalogue, ScriptTool
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.history import MAX_SHOWN_CALLS, MAX_VALUES_CHARS, fit, readable, share
from pai.planning.script.host import seen
from pai.planning.script.models import ScriptIssue
from pai.planning.script.prepared import StepOutcome, outcomes_of
from pai.planning.script.shell_names import ViewKind
from pai.planning.stage_refs import prior_outputs_for_next_stage, stage_label
from pai.planning.staging import stage_digest

#: Planner context of a step: a ``GivenResults``. Only set for a step that may be planned as a script.
GIVEN_CONTEXT_KEY = "given_results"
MAX_GIVEN_CHARS = 16_000  # of all results together, as the model reads them
MAX_GIVEN = 40
_DID_NOT_WORK = frozenset({"failed", "skipped", "cancelled"})
_NUMBER = re.compile(r"\d+")
_ALREADY_THERE = "`{}` is the result of an earlier step and there already"
_USE_IT = "leave this line out and use the name; give something new another name"


class GivenResults(BaseModel):
    """What happened before one step."""

    model_config = ConfigDict(frozen=True)

    entries: tuple[dict[str, Any], ...] = Field(default=(), description="Entries of plan results, with their `stage`")
    notes: str = Field(default="", description="What else happened: why an earlier try failed. Data")
    first_call: int = Field(default=1, ge=1, description="Number of the first call, after an earlier try of the step")

    def ordered(self) -> list[dict[str, Any]]:
        """The entries in the order of the plans: in a result they stand in the order in which they ended."""
        return sorted(self.entries, key=lambda entry: [int(part) for part in _NUMBER.findall(stage_label(entry) or "")])

    @property
    def tried_before(self) -> bool:
        """Whether an earlier try of this step did a part of it already."""
        return self.first_call > 1

    def devices(self) -> frozenset[str]:
        """The ids of the devices that were used."""
        return frozenset(str(entry["device_id"]) for entry in self.entries if entry.get("device_id"))

    def outcomes(self) -> dict[str, StepOutcome]:
        """How the steps ended, by label: what a script that calls nothing prints is known at once."""
        return outcomes_of(prior_outputs_for_next_stage(self.entries))


@dataclass(frozen=True, slots=True)
class GivenCall:
    """A result a script can use by name."""

    name: str  # step1
    tool: str  # server.ls, as the script would call it
    label: str  # s1_c1, as the scheduler knows it
    capability: str


def named_results(given: GivenResults, catalogue: ScriptCatalogue) -> list[GivenCall]:
    """The results that fit a tool of the catalogue, in their order. One of a loop, of a tool that is not there any more or
    of another shape has no name; the model only reads it."""
    usable: dict[int, list[tuple[str, str, str]]] = {}
    for label, one in prior_outputs_for_next_stage(given.ordered()).items():
        found = _tool_of(one, catalogue)
        if found is not None:
            usable.setdefault(_step_of(label), []).append((found, label, str(one["capability"])))
    named = []
    for step, results in usable.items():
        for number, (tool, label, capability) in enumerate(results, 1):
            name = f"step{step}" if len(results) == 1 else f"step{step}_{number}"
            named.append(GivenCall(name, tool, label, capability))
    return named[:MAX_GIVEN]


def shown(given: GivenResults, named: Sequence[GivenCall]) -> str:
    """Every result as the model reads it. Untrusted data: the prompt guard looks at it before the model does."""
    names = {one.label: one.name for one in named}
    parts: list[tuple[str, str]] = []
    for entry in given.ordered()[:MAX_GIVEN]:
        label = stage_label(entry) or ""
        who = names.get(label) or f"step {entry.get('stage')}"
        if entry.get("success") is False or entry.get("status") in _DID_NOT_WORK:
            parts.append((stage_digest([entry]), ""))
        else:
            parts += _returned(who, str(entry.get("capability") or "?"), entry.get("output"))
    room = share([len(text) for _, text in parts[:MAX_SHOWN_CALLS]], MAX_GIVEN_CHARS)
    lines = [f"{front}{fit(text, room)}" for front, text in parts[:MAX_SHOWN_CALLS] if front]
    if len(parts) > MAX_SHOWN_CALLS:
        lines.append(f"- and {len(parts) - MAX_SHOWN_CALLS} more results that are not shown")
    if given.notes:
        lines.append(fit(given.notes, MAX_GIVEN_CHARS // 2))
    return "\n".join(lines)


def _returned(who: str, capability: str, output: Any) -> list[tuple[str, str]]:  # Any: what the capability returned
    """What stands in front of a result, and its text. Of a loop every call, with what it was made for: only that says
    which file a text is from."""
    if not is_fan_out_result(output):
        return [(f"- {who} ({capability}) returned: ", readable(output))]
    return [
        (f"- {who} ({capability} {fit(readable(one.item), MAX_VALUES_CHARS)}) returned: ", readable(one.output))
        if one.ok
        else (f"- {who} ({capability} {fit(readable(one.item), MAX_VALUES_CHARS)}) failed: ", str(one.error or ""))
        for one in ForeachResult.model_validate(output).results
    ]


def lines_of(named: Iterable[GivenCall], catalogue: ScriptCatalogue) -> str:
    """The names with what they stand for, for the prompt."""
    lines = []
    for one in named:
        found = catalogue.find(one.tool)
        returns = catalogue.result_line(found.tool) if found is not None else ""
        lines.append(f"{one.name} = {one.tool}(...)" + (f"  # {returns}" if returns else ""))
    return "\n".join(lines)


def used_in(text: str, named: Iterable[GivenCall]) -> list[GivenCall]:
    """The results a script uses."""
    return [one for one in named if re.search(rf"\b{one.name}\b", text)]


def with_given(text: str, used: Sequence[GivenCall]) -> str:
    """The script with the line above it that gives the results their names."""
    return "; ".join(f"{one.name} = {one.tool}()" for one in used) + "\n" + text if used else text


def made_again(whole: str, used: Iterable[GivenCall]) -> list[ScriptIssue]:
    """Lines below the first that give one of these names a new value: mostly the call itself, made a second time."""
    names = {one.name for one in used}
    try:
        tree = ast.parse(whole)
    except (SyntaxError, ValueError):
        return []  # told when it is checked
    return [
        ScriptIssue(code=ScriptErrorCode.WRONG_USE, line=node.lineno, text=_ALREADY_THERE.format(node.id), hint=_USE_IT)
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in names and node.lineno > 1
    ]


def _step_of(label: str) -> int:
    return int(label[1:].partition("_")[0])


def _tool_of(one: Mapping[str, Any], catalogue: ScriptCatalogue) -> str | None:
    """How a script would have called the tool behind a result."""
    if is_fan_out_result(one["output"]):
        return None
    device = next((known for known in catalogue.devices if known.id == one.get("device_id")), None)
    for tool in catalogue.tools.values():
        if tool.capability != one["capability"] or not _fits(tool, one["output"]):
            continue
        places = catalogue.places(tool.name)
        if device is not None and device in places:
            return f"{device.name}.{tool.name}"
        if not places:
            return tool.name
    return None


def _fits(tool: ScriptTool, output: Any) -> bool:  # Any: what the capability returned
    """Whether the result has the shape the tool promises."""
    if tool.view.kind is ViewKind.NOTHING:
        return False
    try:
        seen(tool.view, output)
    except (RefError, ValueError, OverflowError, OSError):
        return False
    return True


__all__ = [
    "GIVEN_CONTEXT_KEY",
    "GivenCall",
    "GivenResults",
    "lines_of",
    "made_again",
    "named_results",
    "shown",
    "used_in",
    "with_given",
]

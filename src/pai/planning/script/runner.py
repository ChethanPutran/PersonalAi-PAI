"""Works out the values of a script's steps while its plan runs (PAI-ORCH-044, section 6).

The scheduler asks before it starts a step; the results of the steps before are handed in, so there is no state here to
lose. Every value a script worked out is checked before it reaches a capability: its type and size, whether the parameter
may take a result at all, and a path has to be one a listing returned or the script itself wrote.
"""

from __future__ import annotations

import ast
import asyncio
import posixpath
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue, ValidationError

from pai.planning.artifacts import (
    FILE_LIST_REFS_KEY,
    FILE_REFS_KEY,
    file_from_output,
    is_array_file_param,
    is_file_param,
)
from pai.planning.goal_decomposer import fitted_parameters
from pai.planning.large_values import CONTENT_PARAMETERS, READ_BY_MODEL, largest_value
from pai.planning.models import ScriptCall, ScriptCallForm, TaskSpec
from pai.planning.script.bound import LIST_CONTAINERS, BoundValue, bound_value, refused_in_script
from pai.planning.script.check import parse_script
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.history import with_notes
from pai.planning.script.host import RunHost, is_cut, seen
from pai.planning.script.interpreter import arguments_of, printed
from pai.planning.script.language import LANGUAGE_VERSION
from pai.planning.script.model_text import readable
from pai.planning.script.models import MissingReason, PreparedCall, Printed, ScriptFailure, ScriptLimits
from pai.planning.script.prepared import (
    Blocked,
    NotNeeded,
    NotYet,
    Prepared,
    Ready,
    Round,
    Rounds,
    ScriptStepError,
    StepOutcome,
)
from pai.planning.script.program import Program
from pai.planning.script.record import SCRIPT_KEY, ScriptRecord, digest
from pai.planning.script.shell_names import ResultView, ViewKind
from pai.planning.script.table import makes_path, takes_file
from pai.planning.script.trace_view import script_view
from pai.planning.taint import CONDITION, TAINTED_INPUTS_KEY
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.tasks.values import describe_output

#: Harmless in a path: numbers, and what a date is written with.
_FREE_CHARACTERS = frozenset("0123456789-_")


class StoredScriptError(ValueError):
    """A stored script cannot be used any more; the goal has to be planned again."""


class ScriptRunner:
    """One plan's script."""

    def __init__(self, record: ScriptRecord, program: Program, *, approved_before: bool = False) -> None:
        """Use ``from_record``."""
        self.record = record
        self._program = program
        self._written = _pieces_of(program)
        self._folders = frozenset(path.rstrip("/") for path in record.table.constants.values())
        self._approved_before = approved_before

    @classmethod
    def from_record(
        cls, record: ScriptRecord, limits: ScriptLimits | None = None, *, approved_before: bool = False
    ) -> ScriptRunner:
        """The runner of a stored script. It is checked again, as if the model had just written it.

        ``approved_before``: the user approved the whole script, with what it may take from results (``unattended.py``).
        So a value from a result does not make a step ask.

        Raises ``StoredScriptError`` when it was written for another version of the language or is not what it was."""
        if record.language_version != LANGUAGE_VERSION:
            raise StoredScriptError("the script was written for another version of PAI")
        if digest(record.text) != record.sha256:
            raise StoredScriptError("the stored script was changed")
        program = parse_script(
            record.text, record.table, limits or ScriptLimits(), first_call=record.first_call, given=record.given
        )
        if not isinstance(program, Program):
            raise StoredScriptError("the stored script does not pass the checks any more")
        return cls(record, program, approved_before=approved_before)

    @classmethod
    def of_plan(cls, metadata: Mapping[str, Any] | None) -> ScriptRunner | None:
        """The runner of a plan, from its metadata. ``None`` for a plan that is no script.

        Raises ``StoredScriptError`` when the script of a stored plan cannot be used any more."""
        stored = (metadata or {}).get(SCRIPT_KEY)
        if stored is None:
            return None
        try:
            return cls.from_record(ScriptRecord.model_validate(stored))
        except ValidationError as err:
            raise StoredScriptError("the stored script cannot be read") from err

    def note_steps(self, notes: Mapping[str, str]) -> str:
        """The script with what happened to its calls as comments; ``notes`` by the id of the step."""
        return with_notes(self._program, notes)

    async def prepare(self, task: TaskSpec, outcomes: Mapping[str, StepOutcome]) -> Prepared:
        """Whether ``task`` is needed, and the values of its open parameters.

        Args:
            task: A task the compiler made from this script.
            outcomes: The steps that ended, by id. A step that was not needed is not among them.

        Raises:
            ScriptStepError: The values cannot be worked out, or may not be used.
        """
        call = task.script
        if call is None or not call.is_open:
            return Ready()
        # A replay may take its whole second, so it must not hold up everything else that is going on.
        return await asyncio.to_thread(self._prepare, task, call, outcomes)

    def foreseen(self, task: TaskSpec) -> tuple[list[dict[str, Any]], bool]:  # Any: JSON parameters
        """The calls of a step as far as they are known before anything ran, and whether that is everything.

        No call at all is an answer: the script does not come to it. Raises ``ValueError`` for a value that does not fit."""
        call = task.script
        if call is None or not call.is_open:
            return [dict(task.parameters)], True
        known = {name: value for name, value in task.parameters.items() if name not in call.computed}
        answer = arguments_of(self._program, task.id, RunHost(self.record.table), self.record.clock)
        if isinstance(answer, ScriptFailure):
            if answer.cause is None:
                raise ValueError(answer.text)
            return [known], False
        found = []
        for run in answer.runs:
            every = self.record.table.parameters_of(run.tool, task.capability or "", run.arguments)
            found.append({**known, **{name: value for name, value in every.items() if name in call.computed}})
        return found, all(run.failure is None for run in answer.runs)

    async def printed(self, outcomes: Mapping[str, StepOutcome]) -> Printed | ScriptFailure:
        """What the script prints with the results that are there."""
        return await asyncio.to_thread(printed, self._program, RunHost(self.record.table, outcomes), self.record.clock)

    @property
    def given(self) -> Mapping[str, str]:
        """The calls that are never made, and the results of earlier plans they stand for."""
        return self._program.given

    def for_trace(self) -> dict[str, Any]:  # Any: JSON
        """The script as the admin panel shows it: its lines, and where the call of each step stands."""
        return script_view(self._program).model_dump(mode="json")

    @property
    def wants_more(self) -> bool:
        """Whether the script may end with ``more(...)``."""
        return self._program.wants_more

    @property
    def goes_on(self) -> bool:
        """Whether it followed another script of the same request, whose results it uses."""
        return self._program.first_call > 1

    @property
    def next_call(self) -> int:
        """The number the calls of a script after this one start with."""
        return self._program.first_call + len(self._program.calls)

    def view_of(self, step: str) -> ResultView:
        """How the script sees the result of a step."""
        tool = next(site.tool for site in self._program.calls if site.id == step)
        return self.record.table.tools[tool].view

    def _prepare(self, task: TaskSpec, call: ScriptCall, outcomes: Mapping[str, StepOutcome]) -> Prepared:
        answer = arguments_of(self._program, task.id, RunHost(self.record.table, outcomes), self.record.clock)
        if isinstance(answer, ScriptFailure):
            return _no_answer(answer)
        if not answer.runs:
            return NotNeeded()
        if call.form is ScriptCallForm.EACH:
            return self._rounds(task, call, answer.runs, outcomes)
        if len(answer.runs) > 1:  # pragma: no cover - only a call in a loop is made more than once
            raise ScriptStepError(ScriptErrorCode.LIMIT, call.line, "the call is made more than once")
        run = answer.runs[0]
        if run.failure is not None:
            return _no_answer(run.failure)
        return self._ready(task, call, run, outcomes)

    def _rounds(
        self, task: TaskSpec, call: ScriptCall, runs: Sequence[PreparedCall], outcomes: Mapping[str, StepOutcome]
    ) -> Rounds | NotYet:
        """Every round of a step in a loop. One that cannot start is a gap and does not stop the others."""
        found: list[Round] = []
        self._check_turns(task, call, runs, outcomes)
        for run in runs:
            start: Ready | Blocked | ScriptStepError
            if lost := _lost_before(task, call, run.key.round, outcomes):
                found.append(Round(run.key.round, Blocked(lost)))
                continue
            try:
                answer = _no_answer(run.failure) if run.failure is not None else None
                if isinstance(answer, NotYet):
                    return answer
                start = answer or self._ready(task, call, run, outcomes)
            except ScriptStepError as problem:
                start = problem
            found.append(Round(run.key.round, start))
        return Rounds(found)

    def _check_turns(
        self, task: TaskSpec, call: ScriptCall, runs: Sequence[PreparedCall], outcomes: Mapping[str, StepOutcome]
    ) -> None:
        """Python would take turns in a loop; here an earlier step has made all its calls. Nothing of this step runs when
        a later round of that step worked on a file this step needs in an earlier round."""
        own = [(run.key.round, self._paths_of(task.capability or "", run)) for run in runs]
        reads = effect_of(task.capability or "", task.parameters) is CapabilityEffect.READS
        for step, loops in call.beside.items():
            outcome = outcomes.get(step)
            if outcome is None:  # the script did not come to it
                continue
            before = arguments_of(self._program, step, RunHost(self.record.table, outcomes), self.record.clock)
            if isinstance(before, ScriptFailure):
                continue
            read_before = effect_of(outcome.capability) is CapabilityEffect.READS
            for other in before.runs:
                theirs = self._paths_of(outcome.capability, other)
                for round_, mine in own:
                    if other.key.round[:loops] > round_[:loops] and any(
                        _is_same_file(one, two, in_one=read_before, in_two=reads) for one in theirs for two in mine
                    ):
                        raise ScriptStepError("order_matters", call.line, "two rounds of the loop use the same file")

    def _paths_of(self, capability: str, run: PreparedCall, *, only_made: bool = False) -> list[str]:
        """The files and folders one call works on, as far as they are known. ``only_made``: those it makes."""
        try:
            parameters = self.record.table.parameters_of(run.tool, capability, run.arguments)
        except ValueError:  # it cannot run
            return []
        wanted = makes_path if only_made else takes_file
        values = [value for name, value in parameters.items() if wanted(capability, name)]
        every = [path for value in values for path in (value if isinstance(value, list) else [value])]
        return [posixpath.normpath(path) for path in every if isinstance(path, str) and path]

    # -------------------------------------------------------------- checks

    def _ready(
        self,
        task: TaskSpec,
        call: ScriptCall,
        run: PreparedCall,
        outcomes: Mapping[str, StepOutcome],
    ) -> Ready:
        capability = task.capability or ""
        try:
            every = self.record.table.parameters_of(run.tool, capability, run.arguments)
        except ValueError as err:
            raise ScriptStepError(ScriptErrorCode.SCRIPT_ERROR, call.line, str(err)) from err
        values = {name: every[name] for name in call.computed if name in every}
        for name in values:
            if why := refused_in_script(capability, name):
                raise ScriptStepError("value_not_allowed", call.line, why)
        values = self._fitted(task, call, values)
        if capability in READ_BY_MODEL:
            values = readable(capability, values, from_part=self._reads_a_part(call, run, outcomes))
        if (content := values.get(CONTENT_PARAMETERS.get(capability, ""))) is not None:
            self._check_not_half_a_file(call, run, content, outcomes)
        metadata: dict[str, Any] = {}
        records = [self._record_of(capability, name, value, call) for name, value in values.items()]
        bound = [name for name in values if bound_value(capability, name) is not None]
        for name, value in values.items():
            if name in bound:
                self._check_bound(task, call, run, name, value, outcomes)
            elif takes_file(capability, name):
                self._check_path(task, call, name, value, outcomes, metadata)
        untrusted = {step for step, outcome in outcomes.items() if outcome.untrusted}
        tainted = {
            *(values if untrusted & set(call.reads) else ()),
            *([CONDITION] if untrusted & set(call.decided_by) else ()),
        }
        if tainted and not self._approved_before:
            metadata[TAINTED_INPUTS_KEY] = sorted({*((task.metadata or {}).get(TAINTED_INPUTS_KEY) or ()), *tainted})
        return Ready(values, metadata, records, asks_again=tuple(bound))

    def _fitted(self, task: TaskSpec, call: ScriptCall, values: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """The values as the capability declares them; ``"5"`` becomes 5 where a number is needed."""
        try:
            return fitted_parameters(task.capability or "", values, self.record.schemas.get(task.id, {}))
        except ValueError as err:
            raise ScriptStepError("value_does_not_fit", call.line, str(err)) from err

    def _reads_a_part(self, call: ScriptCall, run: PreparedCall, outcomes: Mapping[str, StepOutcome]) -> bool:
        """Whether a text this call was made from was cut by the tool that returned it."""
        for step in call.reads:
            outcome, view = outcomes.get(step), self.view_of(step)
            if outcome is None or view.kind is not ViewKind.VALUE:  # a listing with `limit` is as long as was asked for
                continue
            same = outcome.round(run.key.round)  # of the same round, when both are in the same loop
            if any(is_cut(view, output) for output in ([same.output] if same is not None else outcome.outputs())):
                return True
        return False

    def _check_not_half_a_file(
        self, call: ScriptCall, run: PreparedCall, content: JsonValue, outcomes: Mapping[str, StepOutcome]
    ) -> None:
        """A file is not written with the beginning of a longer one as if that were all of it."""
        for step in call.reads:
            outcome, view = outcomes.get(step), self.view_of(step)
            if outcome is None or not view.at_most:
                continue
            same = outcome.round(run.key.round)
            for output in [same.output] if same is not None else outcome.outputs():
                if is_cut(view, output) and isinstance(content, str) and str(seen(view, output)) in content:
                    raise ScriptStepError(
                        "value_is_a_part",
                        call.line,
                        f"only the first {view.at_most // 1000} KB of that file were read, so the new file would have a "
                        "part of it. Copy a whole file with cp, or pick the lines with grep",
                    )

    @staticmethod
    def _record_of(capability: str, name: str, value: JsonValue, call: ScriptCall) -> dict[str, Any]:
        """For the trace: where a value came from and what it is, never the value."""
        kind = describe_output(value)
        if kind.size_bytes > (limit := largest_value(capability, name)):
            raise ScriptStepError("value_too_large", call.line, f"`{name}` is longer than {limit} bytes")
        return {"param": name, "from_steps": list(call.reads), "kind": kind.kind.value, "size_bytes": kind.size_bytes}

    def _check_bound(
        self,
        task: TaskSpec,
        call: ScriptCall,
        run: PreparedCall,
        name: str,
        value: JsonValue,
        outcomes: Mapping[str, StepOutcome],
    ) -> None:
        """The value of an action that asks every time: one the script wrote itself, or exactly one a result names.

        Stricter than ``_check_path``: nothing is put together from a name and a folder unless it gives a listed file."""
        sources = {step: outcomes[step] for step in (*call.reads, *call.decided_by) if step in outcomes}
        if bound_value(task.capability or "", name) is BoundValue.CONTAINER:
            known = self._containers(sources, task.preferred_device)
            problem = "is not a container docker.ps of that device returned"
        else:
            sender = self.record.table.tools[run.tool].device
            listed = {
                found.path
                for step, one in sources.items()
                for found in self._files(step, one)
                if found.device == sender
            }
            known = listed | self._made_on(sender, task.id, outcomes)
            problem = "is not a file a listing on the sending device returned or an earlier step made there"
        if not isinstance(value, str) or value not in known | self._written_out(value):
            raise ScriptStepError("value_not_from_result", call.line, f"`{name}` {problem}")

    def _written_out(self, value: str) -> set[str]:
        """``value`` when the script wrote it: as one text, or behind a folder it names. Not a whole folder."""
        in_folder = any(
            value.startswith(f"{folder}/") and value.removeprefix(folder).lstrip("/") in self._written
            for folder in self._folders
        )
        return {value} if (value in self._written or in_folder) and ".." not in value.split("/") else set()

    def _containers(self, sources: Mapping[str, StepOutcome], device: str | None) -> set[str]:
        return {
            row["name"]
            for step, outcome in sources.items()
            if outcome.capability == LIST_CONTAINERS and outcome.device_id == device
            for output in outcome.outputs()
            for row in seen(self.view_of(step), output)
            if isinstance(row["name"], str)
        }

    def _made_on(self, device: str, step: str, outcomes: Mapping[str, StepOutcome]) -> set[str]:
        """The files the steps before ``step`` wrote or copied to on ``device``."""
        made: set[str] = set()
        for earlier, outcome in outcomes.items():
            if earlier == step or outcome.device_id != device or outcome.error is not None:
                continue
            calls = arguments_of(self._program, earlier, RunHost(self.record.table, outcomes), self.record.clock)
            for run in () if isinstance(calls, ScriptFailure) else calls.runs:
                worked = outcome.rounds is None or ((one := outcome.round(run.key.round)) is not None and one.ok)
                if worked:
                    made.update(self._paths_of(outcome.capability, run, only_made=True))
        return made

    def _check_path(
        self,
        task: TaskSpec,
        call: ScriptCall,
        name: str,
        value: JsonValue,
        outcomes: Mapping[str, StepOutcome],
        metadata: dict[str, Any],
    ) -> None:
        """A path comes from a listing, or from the script with names a listing gave. Never from a text."""
        capability = task.capability or ""
        known = [
            found for step in call.reads if (outcome := outcomes.get(step)) for found in self._files(step, outcome)
        ]
        makes = makes_path(capability, name)
        devices: set[str] = set()
        for path in value if isinstance(value, list) else [value]:
            if not isinstance(path, str) or ".." in path.split("/"):
                raise ScriptStepError("path_not_from_listing", call.line, f"`{name}` is no path")
            listed = {found.device for found in known if found.path == path} - {""}
            if task.preferred_device is not None:
                listed &= {task.preferred_device}
            if makes and self._may_make(path, known, task.preferred_device):
                continue
            if not makes and (listed or self._is_listed_name(task, path, known)):
                devices |= listed
                continue
            raise ScriptStepError(
                "path_not_from_listing", call.line, f"`{name}` is not a path a listing on that device returned"
            )
        if len(devices) > 1:
            raise ScriptStepError("path_not_from_listing", call.line, f"`{name}` may be a file of two devices")
        if devices and is_file_param(capability, name):
            metadata.setdefault(FILE_REFS_KEY, {})[name] = min(devices)
        elif devices and is_array_file_param(capability, name):
            metadata.setdefault(FILE_LIST_REFS_KEY, {})[name] = min(devices)

    def _is_listed_name(self, task: TaskSpec, path: str, known: Sequence[_Listed]) -> bool:
        """``laptop.downloads + "/" + file.name``: written in the script, and a name that device returned."""
        if _is_made_of(path, self._written | self._folders):
            # `laptop.downloads + "/" + ""` is the whole folder. Only a path that is written out as one may be lost.
            plain = path.rstrip("/")
            harmless = effect_of(task.capability or "", task.parameters) is not CapabilityEffect.HARD_TO_UNDO
            return harmless or (path in self._written and plain not in self._folders)
        here = _names(file for file in known if file.device == task.preferred_device)
        return _is_made_of(path, self._written | self._folders | here)

    def _may_make(self, path: str, known: Sequence[_Listed], device: str | None) -> bool:
        """The path of a new file: also with the name of a file of another device, or beside a listed file."""
        beside = {folder for file in known if file.device == device for folder in _folders(file.path)}
        return _is_made_of(path, self._written | self._folders | _names(known) | beside)

    def _files(self, step: str, outcome: StepOutcome) -> Iterable[_Listed]:
        """The files and folders a step returned: those of a listing, or the one it made."""
        if not outcome.device_id:
            return
        view = self.view_of(step)
        for output in outcome.outputs():
            made = file_from_output(outcome.capability, output, outcome.device_id, step)
            if made is not None:
                yield _Listed(made.device_id, made.path, made.name)
            if view.full_path:
                for row in seen(view, output):
                    yield _Listed(outcome.device_id, row["path"], row["name"])


@dataclass(frozen=True, slots=True)
class _Listed:
    device: str
    path: str
    name: str  # of a listing that looks into folders: "2026/a.log"


def _no_answer(failure: ScriptFailure) -> Blocked | NotYet:
    """Nothing to start: because a step before it has no result, or because of the script itself."""
    problem = ScriptStepError(failure.code, failure.line, failure.text)
    if failure.cause is None:
        raise problem
    step = failure.cause.source.site
    return Blocked(step) if failure.cause.reason is MissingReason.FAILED else NotYet(step, problem)


def _lost_before(
    task: TaskSpec, call: ScriptCall, round_: tuple[int, ...], outcomes: Mapping[str, StepOutcome]
) -> str | None:
    """The step this round needs to have worked and whose call in the same round did not: a copy before a delete."""
    for step, loops in call.beside.items():
        outcome = outcomes.get(step)
        if step not in task.depends_on or outcome is None or outcome.rounds is None:
            continue
        if any(not one.ok and (one.round or ())[:loops] == round_[:loops] for one in outcome.rounds.results):
            return step
    return None


def _is_same_file(one: str, two: str, *, in_one: bool, in_two: bool) -> bool:
    """Whether two paths are the same file, or one is in a folder the other call reads (``in_one``, ``in_two``)."""
    return one == two or (in_one and two.startswith(f"{one}/")) or (in_two and one.startswith(f"{two}/"))


def _pieces_of(program: Program) -> frozenset[str]:
    """Every text the script itself wrote."""
    values = (node.value for node in ast.walk(program.tree) if isinstance(node, ast.Constant))
    return frozenset(value for value in values if isinstance(value, str) and value)


def _names(files: Iterable[_Listed]) -> set[str]:
    """The names of listed files, also in two: ``f"{name}.gz"``, ``f"{path[:-4]}-old{path[-4:]}"``."""
    found = {name for file in files for name in (file.name.strip("/"), posixpath.basename(file.path))}
    return {name for base in found for name in (base, *posixpath.splitext(base)) if name}


def _folders(path: str) -> Iterable[str]:
    """The folders around a file, each also with the ``/`` behind it."""
    while (path := posixpath.dirname(path)) not in ("", "/"):
        yield path
        yield path + "/"


def _is_made_of(path: str, pieces: Iterable[str]) -> bool:
    """Whether ``path`` is nothing but ``pieces`` and harmless characters, one behind the other."""
    usable = [piece for piece in pieces if piece in path]
    reached, todo = {0}, [0]
    while todo:
        start = todo.pop()
        ends = {start + len(piece) for piece in usable if path.startswith(piece, start)}
        if start < len(path) and path[start] in _FREE_CHARACTERS:
            ends.add(start + 1)
        todo += ends - reached
        reached |= ends
    return len(path) in reached

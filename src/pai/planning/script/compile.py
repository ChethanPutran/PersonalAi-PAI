"""Turns a checked script into the tasks PAI runs, one per place that calls a tool (PAI-ORCH-044, section 5).

No model and no I/O. What is known already is written into the task and checked like a task of a JSON plan; the rest gets
the placeholder ``{"$computed": ...}`` and is worked out when the results are there. A script with something that is not
built yet raises ``ScriptNotSupported``, and the goal is planned the other way.
"""

from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain

from pydantic import JsonValue

from pai.planning.artifacts import is_file_param, is_path_like_param
from pai.planning.goal_decomposer import checked_task
from pai.planning.models import ScriptCall, ScriptCallForm, TaskSpec
from pai.planning.plan_links import link_made_files
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.references import REF_KEY, computed, ref_denied
from pai.planning.script.catalogue import TEMP, ScriptCatalogue
from pai.planning.script.devices import ScriptDevice
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.host import CatalogueHost
from pai.planning.script.interpreter import arguments_of
from pai.planning.script.language import LANGUAGE_VERSION, SCHEDULES
from pai.planning.script.models import ScriptClock, ScriptFailure, ScriptRecord
from pai.planning.script.program import Program
from pai.planning.script.reader import UsedCall, read_script
from pai.planning.script.shell_names import CREATE_FILE, READ_FILE, SEND_FILE, WRITE_FILE
from pai.planning.script.sites import CONTENT, Around, SiteUse, site_uses
from pai.security.risk.effects import CapabilityEffect, effect_of

#: The name of the server where a transfer starts from a file PAI holds.
SERVER = "server"
#: Steps that need no device share one place, so that what they change stays in order.
_NO_DEVICE = "pai"
_DELETE = "files.delete"
_MAX_TEXT = 200
_MAX_IN_TITLE = 60
_NOT_YET = {
    Around.LOOP: "a tool is called in a loop",
    Around.CONDITION: "a tool is called under a condition",
    Around.TRY: "a tool is called inside try",
    Around.SCHEDULE: "something is scheduled",
}
_TITLES = {READ_FILE: "Reading {path}", WRITE_FILE: "Writing {path}", CREATE_FILE: "Writing {path}"}
_PLACE_IN_TITLE = re.compile(r"\{(\w+)\}")
#: The replay could not say, because results are missing. Every other failure is a mistake of the script.
_NO_ANSWER_YET = frozenset({ScriptErrorCode.UNDECIDED, ScriptErrorCode.VALUE_MISSING})


class ScriptNotSupported(ValueError):
    """This script cannot be run as tasks. The text is for the log and the trace."""

    def __init__(self, text: str, line: int) -> None:
        """``line`` of the script."""
        super().__init__(f"line {line}: {text}")
        self.line = line


@dataclass(frozen=True, slots=True)
class CompiledScript:
    """The tasks of a script, in the order of the script, and what is kept with the plan to run them."""

    tasks: list[TaskSpec]
    record: ScriptRecord


@dataclass(slots=True)
class _Step:
    """One place that calls a tool, while its task is made."""

    use: SiteUse
    call: UsedCall
    known: dict[str, JsonValue]  # by the names of the script
    later: dict[str, str]  # parameter of the script that is worked out later -> its text
    task: TaskSpec = field(default_factory=TaskSpec)
    places: frozenset[str] = frozenset()
    effect: CapabilityEffect = CapabilityEffect.READS

    @property
    def id(self) -> str:
        return self.use.site.id


def compile_script(
    program: Program, catalogue: ScriptCatalogue, inputs: PlanningInputs, clock: ScriptClock, goal: str
) -> CompiledScript:
    """Make the tasks of ``program``.

    Args:
        program: A script that passed the language check and the tool checks.
        catalogue: The names it was written with.
        inputs: What the planner knew: the schemas a task has to fit, the devices and their folders.
        clock: The start time of the plan. It is kept, so that every later look at the script gives the same values.
        goal: The user's words, for the checks tasks go through.

    Raises:
        ScriptNotSupported: Something in it is not built yet, or a step does not pass the checks of a plan.
    """
    return _Compiler(program, catalogue, inputs, clock, goal).run()


def parameters_of(call: UsedCall, given: Mapping[str, JsonValue], catalogue: ScriptCatalogue) -> dict[str, JsonValue]:
    """What the capability is called with when the script gives ``given``. Whatever is not in it is left out."""
    if call.capability in (READ_FILE, WRITE_FILE, CREATE_FILE):
        return _file_parameters(call.capability, given)
    parameters: dict[str, JsonValue] = {}
    for parameter in call.found.tool.parameters:
        value = given.get(parameter.name)
        if value is None:
            continue  # `limit=None` means: not given
        if parameter.is_device:
            value = _label(catalogue.device(str(value)), catalogue)
        elif isinstance(value, dict) and "path" in value and is_path_like_param(call.capability, parameter.target):
            value = value["path"]  # `server.cat(file)`: a file of a listing stands for its path
        elif parameter.wording != "{}":
            value = parameter.wording.format(value)
        elif parameter.inside:
            value = {parameter.inside: value}
        parameters[parameter.target] = value
    return parameters


def _file_parameters(capability: str, given: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """``open`` is one call that reads, or one that writes everything at once."""
    path = {} if given.get("path") is None else {"name" if capability == CREATE_FILE else "path": given["path"]}
    if capability == READ_FILE:
        return {**path, **{name: value for name, value in given.items() if name in ("head", "tail") and value}}
    content = {"content": given[CONTENT]} if CONTENT in given else {}
    return {**path, **content, **({"append": True} if given.get("mode") == "a" else {})}


def _label(device: ScriptDevice | None, catalogue: ScriptCatalogue) -> str:
    """How a parameter names a device: as the user does, because they read it when they are asked. The id if two are alike."""
    if device is None:
        raise ValueError("not a device")
    alike = [other for other in catalogue.devices if other.label.casefold() == device.label.casefold()]
    return device.label if len(alike) == 1 else device.id


class _Compiler:
    """One run."""

    def __init__(
        self, program: Program, catalogue: ScriptCatalogue, inputs: PlanningInputs, clock: ScriptClock, goal: str
    ) -> None:
        self._program = program
        self._catalogue = catalogue
        self._inputs = inputs
        self._clock = clock
        self._goal = goal
        self._host = CatalogueHost(catalogue)
        self._calls = {call.node: call for call in read_script(program, catalogue).calls}
        self._steps: dict[str, _Step] = {}

    def run(self) -> CompiledScript:
        """Make every task, then the order between them."""
        uses = site_uses(self._program, self._catalogue)
        for use in uses:
            self._refuse_what_is_not_built(use)
        for use in uses:
            step = self._step(use)
            step.task = self._task(step)
            step.places = self._places(step)
            step.effect = effect_of(step.call.capability, step.task.parameters)
            self._steps[step.id] = step
        for step in self._steps.values():
            self._order(step)
        tasks = [step.task for step in self._steps.values()]
        link_made_files(tasks)
        text = self._program.text
        record = ScriptRecord(
            text=text,
            sha256=hashlib.sha256(text.encode()).hexdigest(),
            clock=self._clock,
            language_version=LANGUAGE_VERSION,
            devices={device.name: device.id for device in self._catalogue.devices if device.online},
        )
        return CompiledScript(tasks, record)

    @staticmethod
    def _refuse_what_is_not_built(use: SiteUse) -> None:
        if use.site.tool in SCHEDULES:
            raise ScriptNotSupported(_NOT_YET[Around.SCHEDULE], use.site.line)
        for around, text in _NOT_YET.items():
            if around in use.around:
                raise ScriptNotSupported(text, use.site.line)

    # -------------------------------------------------------------- one step

    def _step(self, use: SiteUse) -> _Step:
        """What is known about its arguments before anything ran."""
        call = self._calls.get(use.node)
        if call is None:
            raise ScriptNotSupported("a call the reader did not find", use.site.line)
        answer = arguments_of(self._program, use.site.id, self._host, self._clock)
        if isinstance(answer, ScriptFailure):
            if answer.code not in _NO_ANSWER_YET:
                raise ScriptNotSupported(answer.text, answer.line)
            return self._undecided_step(use, call)
        if len(answer.runs) != 1:
            if not answer.runs and use.decided_by:
                return self._undecided_step(use, call)
            raise ScriptNotSupported("a call that is never made", use.site.line)
        run = answer.runs[0]
        return _Step(use, call, run.arguments, {name: self._text_of(call, name) for name in run.missing})

    def _undecided_step(self, use: SiteUse, call: UsedCall) -> _Step:
        """Whether it runs is not known yet. What is written out in the call is known all the same."""
        known: dict[str, JsonValue] = {}
        for name, node in call.arguments.items():
            text = call.text(name)
            if text is not None:
                known[name] = text
            elif isinstance(node, ast.Constant) and isinstance(node.value, str | int | float | None):
                known[name] = node.value
        every = {*call.arguments, *use.reads}
        return _Step(use, call, known, {name: self._text_of(call, name) for name in every if name not in known})

    def _text_of(self, call: UsedCall, name: str) -> str:
        """The argument as the script writes it, for the view of the plan."""
        node = call.arguments.get(name)
        text = " ".join(ast.unparse(node).split()) if node is not None else "what the script wrote"
        return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 1] + "…"

    def _task(self, step: _Step) -> TaskSpec:
        call, tool, line = step.call, step.call.found.tool, step.use.site.line
        device = call.found.device
        try:
            parameters = parameters_of(call, step.known, self._catalogue)
        except ValueError as err:
            raise ScriptNotSupported(f"{call.name}: {err}", line) from err
        parameters |= dict(tool.fixed)
        later = self._later(step)
        made_by = ""
        if tool.device_parameter:
            parameters[tool.device_parameter] = _label(device, self._catalogue) if device is not None else SERVER
        if call.name.startswith(f"{TEMP}.") and call.capability == SEND_FILE:
            made_by = self._made_by_pai(step)
            parameters.pop("path", None)
        elif call.capability == CREATE_FILE and "append" in parameters:
            raise ScriptNotSupported("a file PAI holds cannot be added to", line)
        for name in later:
            if why := ref_denied(call.capability, name):
                raise ScriptNotSupported(why, line)
        try:
            task = checked_task(
                step.id,
                self._title(step),
                call.capability,
                parameters,
                self._inputs,
                later=frozenset({*later, *(["path"] if made_by else [])}),
                device=device.id if device is not None and not tool.device_parameter else None,
                goal=self._goal,
            )
        except ValueError as err:
            raise ScriptNotSupported(f"{call.name}: {err}", line) from err
        task.parameters |= {name: computed(text) for name, text in later.items()}
        if made_by:
            task.parameters["path"] = {REF_KEY: {"task": made_by}}
            task.depends_on = [made_by]
        decided = self._in_order(step.use.decided_by)
        task.script = ScriptCall(
            line=line,
            form=ScriptCallForm.MAYBE if decided else ScriptCallForm.ONCE,
            computed=later,
            reads=self._in_order(frozenset(chain.from_iterable(step.use.reads[name] for name in step.later))),
            decided_by=decided,
        )
        return task

    @staticmethod
    def _later(step: _Step) -> dict[str, str]:
        """The parameters of the capability that are worked out later. ``mode`` of a file is no parameter."""
        if step.call.capability in (READ_FILE, WRITE_FILE, CREATE_FILE):
            path = "name" if step.call.capability == CREATE_FILE else "path"
            names = {"path": path, CONTENT: CONTENT, "head": "head", "tail": "tail"}
        else:
            names = {part.name: part.target for part in step.call.found.tool.parameters}
        return {names[name]: text for name, text in sorted(step.later.items()) if name in names}

    def _made_by_pai(self, step: _Step) -> str:
        """``temp.send("x.md", laptop)`` sends what an earlier step wrote with ``temp.open("x.md", "w")``."""
        name = step.known.get("path")
        for earlier in reversed(self._steps.values()):
            if earlier.call.capability == CREATE_FILE and name is not None and earlier.known.get("path") == name:
                return earlier.id
        raise ScriptNotSupported("a file PAI holds is sent that no earlier step made", step.use.site.line)

    @staticmethod
    def _title(step: _Step) -> str:
        """What the user reads while it runs. A value that is not known yet is left open."""
        doing = _TITLES.get(step.call.capability) or step.call.found.tool.doing or step.call.capability

        def value(place: re.Match[str]) -> str:
            known = step.known.get(place.group(1))
            text = " ".join(str(known).split()) if known is not None else "…"
            return text if len(text) <= _MAX_IN_TITLE else text[: _MAX_IN_TITLE - 1] + "…"

        return _PLACE_IN_TITLE.sub(value, doing)

    # -------------------------------------------------------------- order

    def _places(self, step: _Step) -> frozenset[str]:
        """The devices it works on. A copy between two devices works on both."""
        found = {step.call.found.device.id} if step.call.found.device is not None else set()
        for parameter in step.call.found.tool.parameters:
            other = self._catalogue.device(str(step.known.get(parameter.name))) if parameter.is_device else None
            if other is not None:
                found.add(other.id)
        return frozenset(found or {_NO_DEVICE})

    def _order(self, step: _Step) -> None:
        """What has to have ended, and what has to have worked, before this step starts (section 5.4)."""
        earlier = [other for other in self._steps.values() if _number(other.id) < _number(step.id)]
        script = step.task.script
        needed = frozenset({*script.reads, *script.decided_by}) if script is not None else frozenset[str]()
        worked = [other.id for other in earlier if _saves_what_is_lost(other, step, self._steps)]
        step.task.depends_on = [*step.task.depends_on, *(name for name in worked if name not in step.task.depends_on)]
        after = list(self._in_order(needed.difference(step.task.depends_on)))
        waited = self._waited_for([*after, *step.task.depends_on])
        for other in reversed(earlier):
            both_read = CapabilityEffect.READS is step.effect is other.effect
            if other.id not in waited and not both_read and step.places & other.places:
                after.append(other.id)
                waited |= self._waited_for([other.id])
        step.task.after = sorted(after, key=_number)

    def _waited_for(self, steps: Sequence[str]) -> set[str]:
        """These steps and every step before them, directly or through another."""
        found: set[str] = set()
        todo = list(steps)
        while todo:
            name = todo.pop()
            if name not in found:
                found.add(name)
                task = self._steps[name].task
                todo += [*task.after, *task.depends_on]
        return found

    @staticmethod
    def _in_order(names: frozenset[str]) -> tuple[str, ...]:
        return tuple(sorted(names, key=_number))


def _number(site: str) -> int:
    return int(site[1:])


def _saves_what_is_lost(earlier: _Step, step: _Step, steps: Mapping[str, _Step]) -> bool:
    """``server.cp(a, b)`` and then ``server.rm(a)``: when the copy fails, the original must stay.

    A failed step does not stop the others, so a step that cannot be undone asks here for the steps before it that took
    something from the same file. Two files nobody can tell apart yet count as the same."""
    if step.effect is not CapabilityEffect.HARD_TO_UNDO or earlier.effect is CapabilityEffect.READS:
        return False
    if earlier.call.capability == _DELETE:
        return False  # it saves nothing: one file that could not be deleted does not stop the next
    lost = _files(step)
    sources = {earlier.id, *chain.from_iterable(earlier.use.reads.values())}
    todo = list(sources)
    while todo:  # written with a text, which was made from a text, which was read from the file
        for name in chain.from_iterable(steps[todo.pop()].use.reads.values()):
            if name not in sources:
                sources.add(name)
                todo.append(name)
    return any(_may_be_same(one, other) for one in lost for name in sources for other in _files(steps[name]))


def _files(step: _Step) -> list[tuple[str, str | None]]:
    """The files a step is given: device and path, ``None`` for one that is worked out later."""
    device = step.call.found.device.id if step.call.found.device is not None else _NO_DEVICE
    capability = step.call.capability
    found: list[tuple[str, str | None]] = []
    for name, value in step.task.parameters.items():
        if is_path_like_param(capability, name) or is_file_param(capability, name):
            found.append((device, value.rstrip("/") if isinstance(value, str) else None))
    return found


def _may_be_same(one: tuple[str, str | None], other: tuple[str, str | None]) -> bool:
    (device, path), (other_device, other_path) = one, other
    if device != other_device:
        return False
    if path is None or other_path is None:
        return True
    return path == other_path or path.startswith(f"{other_path}/") or other_path.startswith(f"{path}/")

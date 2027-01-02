"""Turns a checked script into the tasks PAI runs, one per place that calls a tool (PAI-ORCH-044, section 5).

No model and no I/O. What is known already is written into the task and checked like a task of a JSON plan; the rest gets
the placeholder ``{"$computed": ...}`` and is worked out when the results are there. A script with something that is not
built yet raises ``ScriptNotSupported``, and the goal is planned the other way.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain
from typing import Any

from pydantic import JsonValue

from pai.planning.artifacts import PRODUCERS
from pai.planning.goal_decomposer import ClarificationNeeded, checked_task
from pai.planning.models import STEP_TITLE_MAX_CHARS, ScriptCall, ScriptCallForm, TaskSpec
from pai.planning.plan_links import link_made_files
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.references import REF_KEY, computed
from pai.planning.schedule_checks import SCHEDULE_CAPABILITY_ID
from pai.planning.script.alone import NotAlone, stand_alone
from pai.planning.script.bound import LIST_CONTAINERS, BoundValue, bound_value, refused_in_script
from pai.planning.script.catalogue import NOTIFY, TEMP, NamedTool, ScriptCatalogue, ScriptTool
from pai.planning.script.check import parse_script
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.host import RunHost
from pai.planning.script.interpreter import arguments_of, printed
from pai.planning.script.language import OPEN, SCHEDULE_PARAMETERS
from pai.planning.script.loops import Loops, rounds_of
from pai.planning.script.models import Printed, ScriptClock, ScriptFailure
from pai.planning.script.program import Program
from pai.planning.script.reader import UsedCall, read_script
from pai.planning.script.record import ScriptRecord
from pai.planning.script.scheduled import DIGEST_KEY, SCHEDULED_SCRIPT_KEY, SCRIPT_RUN, ScheduledScript
from pai.planning.script.shell_names import CREATE_FILE, KEEP_FILE, READ_FILE, SEND_FILE, WRITE_FILE
from pai.planning.script.sites import CONTENT, Around, SiteUse, site_uses
from pai.planning.script.table import PARTS_OF_FILE, label, makes_path, table_of, takes_file
from pai.planning.script.unattended import NOTIFICATION, NotUnattended, check_unattended
from pai.planning.script.when import TimeMistake, schedule_time
from pai.planning.script.wording import when_it_runs
from pai.security.risk.effects import CapabilityEffect, effect_of

#: The name of the server where a transfer starts from a file PAI holds.
SERVER = "server"
#: Steps that need no device share one place, so that what they change stays in order.
_NO_DEVICE = "pai"
_DELETE = "files.delete"
_CONTAINER_STATS = "docker.stats"
_MAX_TEXT = 200
_MAX_IN_TITLE = 60
_HELD_BY_PAI = frozenset({CREATE_FILE, KEEP_FILE})
_TITLES = {READ_FILE: "Reading {path}", WRITE_FILE: "Writing {path}", CREATE_FILE: "Writing {path}"}
#: ``@at`` and ``@every`` as a tool: the step makes the schedule and does not run what is scheduled.
_SCHEDULE = NamedTool(
    ScriptTool(name="schedule", capability=SCHEDULE_CAPABILITY_ID, doing='Scheduling for "{when}": ')
)
#: What a schedule can never do (``ScheduleValidator``): it would make more of itself.
_NOT_SCHEDULABLE = ("schedule.", "task.")
_PLACE_IN_TITLE = re.compile(r"\{(\w+)\}")
#: The replay could not say, because results are missing. Every other failure is a mistake of the script.
_NO_ANSWER_YET = frozenset({ScriptErrorCode.UNDECIDED, ScriptErrorCode.VALUE_MISSING})


class ScriptNotSupported(ValueError):
    """This script cannot be run as tasks. The text is for the log and the trace."""

    def __init__(self, text: str, line: int) -> None:
        """``line`` of the script."""
        super().__init__(f"line {line}: {text}")
        self.text = text
        self.line = line


class NotInALoop(ScriptNotSupported):
    """A loop whose calls cannot be made for all rounds at once, or that may not change anything."""


class ValueFromText(ScriptNotSupported):
    """A script takes a value out of a result that has to be written out, so that it is seen and approved as it is."""


class ValueNotGiven(ScriptNotSupported):
    """A tool needs to be told something the script leaves open. The text is for the model, which can write it or ask."""


class ScheduleMistake(ScriptNotSupported):
    """What is scheduled cannot run on its own, or at no such time. The text is for the model, which can write it anew."""


@dataclass(frozen=True, slots=True)
class CompiledScript:
    """The tasks of a script, in the order of the script, and what is kept with the plan to run them."""

    tasks: list[TaskSpec]
    record: ScriptRecord
    #: Step -> its parameter that is worked out when it runs -> the steps whose results it comes from.
    sources: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)


@dataclass(slots=True)
class _Step:
    """One place that calls a tool, while its task is made."""

    use: SiteUse
    call: UsedCall
    known: dict[str, JsonValue]  # by the names of the script
    later: dict[str, str]  # parameter of the script that is worked out later -> its text
    sure: bool = True  # it is known that the script comes to it
    given: bool = False  # the result of an earlier plan: there is no task
    task: TaskSpec = field(default_factory=TaskSpec)
    places: frozenset[str] = frozenset()
    effect: CapabilityEffect = CapabilityEffect.READS

    @property
    def id(self) -> str:
        return self.use.site.id

    @property
    def in_loop(self) -> bool:
        return Around.LOOP in self.use.around


def compile_script(
    program: Program,
    catalogue: ScriptCatalogue,
    inputs: PlanningInputs,
    clock: ScriptClock,
    goal: str,
    *,
    changing_loops: bool = False,
    scheduled_scripts: bool = False,
) -> CompiledScript:
    """Make the tasks of ``program``.

    Args:
        program: A script that passed the language check and the tool checks.
        catalogue: The names it was written with.
        inputs: What the planner knew: the schemas a task has to fit, the devices and their folders.
        clock: The start time of the plan. It is kept, so that every later look at the script gives the same values.
        goal: The user's words, for the checks tasks go through.
        changing_loops: A loop may change something (``orchestration.script_changing_loops``).
        scheduled_scripts: A schedule may run a whole script (``orchestration.script_schedules``).

    Raises:
        ScriptNotSupported: Something in it is not built yet, or a step does not pass the checks of a plan.
    """
    return _Compiler(
        program, catalogue, inputs, clock, goal, changing_loops=changing_loops, scheduled_scripts=scheduled_scripts
    ).run()


class _Compiler:
    """One run."""

    def __init__(
        self,
        program: Program,
        catalogue: ScriptCatalogue,
        inputs: PlanningInputs,
        clock: ScriptClock,
        goal: str,
        *,
        changing_loops: bool,
        scheduled_scripts: bool,
    ) -> None:
        self._program = program
        self._catalogue = catalogue
        self._inputs = inputs
        self._clock = clock
        self._goal = goal
        self._changing_loops = changing_loops
        self._scheduled_scripts = scheduled_scripts
        self._loops = Loops(program.tree)
        self._table = table_of(program, catalogue)
        self._host = RunHost(self._table)
        self._calls = {call.node: call for call in read_script(program, catalogue).calls}
        self._scheduled = _scheduled_functions(program)
        self._calls |= {node: _schedule_call(node, program) for node in self._scheduled}
        self._steps: dict[str, _Step] = {}
        self._made: frozenset[str] = frozenset()  # the calls that may be made

    def run(self) -> CompiledScript:
        """Make every task, then the order between them."""
        # (a call in a scheduled function is no place of this script: it belongs to the schedule)
        uses = site_uses(self._program, self._catalogue)
        for use in uses:
            if use.needs_round_before:  # all rounds of a step run before the next step starts
                raise NotInALoop("a call in a loop that depends on the round before", use.site.line)
        given = self._program.given
        found = [self._given_step(use) if use.site.id in given else self._step(use) for use in uses]
        self._made = frozenset(step.id for step in found if step is not None)
        for step in found:
            if step is None:  # the script never comes to it, whatever the results are
                continue
            if step.given:
                self._steps[step.id] = step
                continue
            step.task = self._schedule_task(step) if step.use.node in self._scheduled else self._task(step)
            step.places = self._places(step)
            step.effect = effect_of(step.call.capability, step.task.parameters)
            if step.in_loop:
                self._fit_into_loop(step)
            self._steps[step.id] = step
        made = [step for step in self._steps.values() if not step.given]
        for step in made:
            self._order(step)
        tasks = [step.task for step in made]
        link_made_files(tasks)
        schemas = {step.id: self._open_schema(step) for step in made if step.later}
        program = self._program
        record = ScriptRecord.of(
            program.text, self._clock, self._table, schemas, program.first_call, tuple(given.values())
        )
        return CompiledScript(tasks, record, {step.id: self._sources(step) for step in made})

    # -------------------------------------------------------------- one step

    def _given_step(self, use: SiteUse) -> _Step:
        """The result of an earlier plan. Nothing is called; it only says where a value comes from."""
        call = self._calls.get(use.node)
        if call is None:
            raise ScriptNotSupported("a result the reader did not find", use.site.line)
        return _Step(use, call, {}, {}, given=True)

    def _step(self, use: SiteUse) -> _Step | None:
        """What is known about its arguments before anything ran. ``None`` for a call that is never made."""
        call = self._calls.get(use.node)
        if call is None:
            raise ScriptNotSupported("a call the reader did not find", use.site.line)
        answer = arguments_of(self._program, use.site.id, self._host, self._clock)
        if isinstance(answer, ScriptFailure):
            if answer.code not in _NO_ANSWER_YET and use.node in self._scheduled:
                raise ScheduleMistake(f"the time of a schedule is written as text: {answer.text}", answer.line)
            if answer.code not in _NO_ANSWER_YET:
                raise ScriptNotSupported(answer.text, answer.line)
            return self._undecided_step(use, call)
        if not answer.runs:
            return None
        # In a loop: what is the same in every round is known now, the rest is worked out per round.
        every = {name for run in answer.runs for name in (*run.arguments, *run.missing)}
        first = answer.runs[0].arguments
        known = {
            name: first[name]
            for name in every
            if all(name in run.arguments and _is_same(run.arguments[name], first.get(name)) for run in answer.runs)
        }
        return _Step(use, call, known, {name: self._text_of(call, name) for name in every if name not in known})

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
        later = {name: self._text_of(call, name) for name in every if name not in known}
        return _Step(use, call, known, later, sure=False)

    def _text_of(self, call: UsedCall, name: str) -> str:
        """The argument as the script writes it, for the view of the plan."""
        node = call.arguments.get(name)
        text = " ".join(ast.unparse(node).split()) if node is not None else "what the script wrote"
        return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 1] + "…"

    def _task(self, step: _Step) -> TaskSpec:
        call, tool, line = step.call, step.call.found.tool, step.use.site.line
        device = call.found.device
        try:
            parameters = self._table.parameters_of(step.use.site.tool, call.capability, step.known)
        except ValueError as err:
            raise ScriptNotSupported(f"{call.name}: {err}", line) from err
        parameters |= dict(tool.fixed)
        later = self._later(step)
        if PARTS_OF_FILE & later.keys():
            parameters.pop("length", None)  # how many lines is worked out later, and a read takes only one of them
        made_by = ""
        if tool.device_parameter:
            parameters[tool.device_parameter] = label(device, self._catalogue) if device is not None else SERVER
        if call.name.startswith(f"{TEMP}.") and call.capability == SEND_FILE:
            made_by = self._made_by_pai(step)
            parameters.pop("path", None)
        elif call.capability in _HELD_BY_PAI and "append" in parameters:
            raise ScriptNotSupported("a file PAI holds cannot be added to", line)
        for name in later:
            if why := refused_in_script(call.capability, name):
                raise ValueFromText(why, line)
            self._refuse_container_from_elsewhere(step, name)
            self._refuse_path_from_text(step, name)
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
        except ClarificationNeeded as err:
            names = ", ".join(f"`{issue.parameter}`" for issue in err.issues)
            raise ValueNotGiven(f"`{call.name}` has to be told {names}", line) from err
        except ValueError as err:
            raise ScriptNotSupported(f"{call.name}: {err}", line) from err
        task.parameters |= {name: computed(text) for name, text in later.items()}
        if made_by:
            task.parameters["path"] = {REF_KEY: {"task": made_by}}
            task.depends_on = [made_by]
        task.script = self._script_call(step, later)
        return task

    def _script_call(self, step: _Step, later: dict[str, str]) -> ScriptCall:
        decided = self._in_order(step.use.decided_by)
        return ScriptCall(
            line=step.use.site.line,
            form=_form_of(step, decided),
            computed=later,
            reads=self._in_order(frozenset(chain.from_iterable(step.use.reads[name] for name in step.later))),
            decided_by=decided,
            in_try=step.use.in_try,
        )

    # -------------------------------------------------------------- schedules

    def _schedule_task(self, step: _Step) -> TaskSpec:
        """The step that makes a schedule: of one call whose values are known now, or of a script (PAI-ORCH-045, 5)."""
        line, function = step.use.site.line, self._scheduled[step.use.node]
        if step.in_loop:
            raise ScriptNotSupported("a schedule is made in a loop", line)
        if step.later:
            raise ScriptNotSupported("the time of a schedule is worked out from a result", line)
        if SCHEDULE_CAPABILITY_ID not in self._inputs.capabilities:
            raise ScriptNotSupported("nothing can be scheduled here", line)
        try:
            time = schedule_time(step.use.site.tool, step.known.get("when"), step.known.get("tz"), self._clock)
            alone = stand_alone(self._program, function)
        except (TimeMistake, NotAlone) as err:
            raise ScheduleMistake(str(err), line) from err
        doing, what, script = self._what_runs(alone, function, line)
        title = self._title(step) + doing
        task = checked_task(
            step.id,
            title if len(title) <= STEP_TITLE_MAX_CHARS else title[: STEP_TITLE_MAX_CHARS - 1] + "…",
            SCHEDULE_CAPABILITY_ID,
            {**what, **time.parameters()},
            self._inputs,
            later=frozenset(),
            device=None,
            goal=self._goal,
        )
        task.script = self._script_call(step, {})
        if script is not None:
            task.metadata = {**task.metadata, SCHEDULED_SCRIPT_KEY: script.model_dump(mode="json")}
        return task

    def _what_runs(
        self, text: str, function: ast.FunctionDef, line: int
    ) -> tuple[str, dict[str, Any], ScheduledScript | None]:  # Any: JSON parameters
        """What a scheduled function does: in words, as parameters of ``schedule.create``, and as a script when it is more
        than one call whose values are known now."""
        name = function.name
        program = parse_script(text, self._catalogue, self._program.limits)
        if not isinstance(program, Program):
            raise ScriptNotSupported(f"`{name}` does not stand alone: {program[0].text}", line)
        if program.asking:
            raise ScheduleMistake(f"nobody is there to answer when `{name}` runs, so it cannot ask or end with more", line)
        try:
            alone = compile_script(
                program,
                self._catalogue,
                self._inputs,
                self._clock.later(),
                self._goal,
                changing_loops=self._changing_loops,
            )
        except ValueNotGiven as err:
            raise ValueNotGiven(err.text, line) from err
        except ValueFromText as err:
            if not self._scheduled_scripts:
                raise ScriptNotSupported(f"in `{name}`: {err.text}", line) from err
            raise ScheduleMistake(f"nobody is there to read it when `{name}` runs: {err.text}", line) from err
        except ScriptNotSupported as err:
            raise ScriptNotSupported(f"in `{name}`: {err.text}", line) from err
        if any(str(made.capability).startswith(_NOT_SCHEDULABLE) for made in alone.tasks):
            raise ScheduleMistake(f"`{name}` runs at its time and cannot make, change or delete schedules", line)
        said = printed(program, RunHost(alone.record.table), alone.record.clock)
        task = alone.tasks[0] if len(alone.tasks) == 1 else None
        known = task is not None and task.script is not None and not task.script.is_open
        if task is None or not known or not isinstance(said, Printed) or said.missing:
            if not self._scheduled_scripts:
                raise ScriptNotSupported(f"`{name}` works something out when it runs", line)
            return self._script_that_runs(function, program, alone, line)
        device = {"target_device_id": task.preferred_device} if task.preferred_device else {}
        if task.capability == NOTIFICATION:
            # A reminder. `notify` without a device means the user, wherever they are then.
            anywhere = program.calls[0].tool == NOTIFY
            told = {"title": task.parameters["title"], "body": task.parameters["message"]}
            return str(task.name), {**told, **({} if anywhere else device)}, None
        return str(task.name), {
            "title": task.name,
            "capability": task.capability,
            "parameters": task.parameters,
            **device,
        }, None

    @staticmethod
    def _script_that_runs(
        function: ast.FunctionDef, program: Program, alone: CompiledScript, line: int
    ) -> tuple[str, dict[str, Any], ScheduledScript]:  # Any: JSON parameters
        """A whole script on a schedule, when everything in it can be approved before it runs."""
        name = function.name
        if not alone.tasks:
            raise ScheduleMistake(f"`{name}` calls nothing, and nobody sees what it prints: notify the user", line)
        try:
            check_unattended(alone.tasks, alone.sources, {call.id: call.tool for call in program.calls})
        except NotUnattended as err:
            raise ScheduleMistake(f"in `{name}`: {err}", line) from err
        to_the_user = {call.id for call in program.calls if call.tool == NOTIFY}
        script = ScheduledScript.of(alone.record, alone.tasks, to_the_user=to_the_user)
        title = _title_of(function)
        return title, {"title": title, "capability": SCRIPT_RUN, "parameters": {DIGEST_KEY: script.record.sha256}}, script

    def _open_schema(self, step: _Step) -> dict[str, Any]:  # Any: a JSON schema
        """What the parameters that are worked out later have to fit. Kept with the plan: a tool can change."""
        schema = self._catalogue.schema(step.call.capability)
        names = step.task.script.computed if step.task.script is not None else {}
        return {
            "properties": {name: part for name, part in (schema.get("properties") or {}).items() if name in names},
            "required": [name for name in schema.get("required") or () if name in names],
        }

    @staticmethod
    def _names(step: _Step) -> dict[str, str]:
        """Each parameter of the tool -> its name in the capability. ``mode`` of a file is no parameter."""
        if step.call.capability == READ_FILE or step.call.found.tool.name == OPEN:
            path = "name" if step.call.capability in _HELD_BY_PAI else "path"
            return {"path": path, CONTENT: CONTENT, "head": "head", "tail": "tail"}
        return {part.name: part.target for part in step.call.found.tool.parameters}

    def _later(self, step: _Step) -> dict[str, str]:
        """The parameters of the capability that are worked out later, and their text in the script."""
        names = self._names(step)
        return {names[name]: text for name, text in sorted(step.later.items()) if name in names}

    def _sources(self, step: _Step) -> dict[str, frozenset[str]]:
        names, reads = self._names(step), step.use.reads
        return {names[name]: reads[name] if name in reads else frozenset() for name in step.later if name in names}

    def _refuse_path_from_text(self, step: _Step, parameter: str) -> None:
        """A path worked out from a listing is fine, one read in a text is not: the run would refuse it (section 6.2)."""
        capability = step.call.capability
        if not takes_file(capability, parameter) or makes_path(capability, parameter):
            return
        read = {*chain.from_iterable(step.use.reads[name] for name in step.later)}
        if not read and step.in_loop:  # `for path in ["/a", "/b"]`: the script wrote them itself
            return
        sources = read | step.use.decided_by
        steps = [self._steps[source] for source in sources if source in self._steps]
        if not any(self._gives_files(one) for one in steps):
            if acting := [one.call.name for one in steps if one.effect is not CapabilityEffect.READS]:
                raise ValueNotGiven(
                    f"`{step.call.name}` needs a file that a call returned, and `{acting[0]}` returns none",
                    step.use.site.line,
                )
            raise ValueFromText("a path that no listing returned", step.use.site.line)

    def _refuse_container_from_elsewhere(self, step: _Step, parameter: str) -> None:
        """Only a name ``docker.ps`` of the same device returned, or one the script wrote itself in a loop."""
        if bound_value(step.call.capability, parameter) is not BoundValue.CONTAINER:
            return
        read = {*chain.from_iterable(step.use.reads[name] for name in step.later)}
        if not read and step.in_loop:
            return
        sources = [self._steps[source].call for source in read | step.use.decided_by if source in self._steps]
        if not any(call.capability == LIST_CONTAINERS and call.device == step.call.device for call in sources):
            if stats := [call.name for call in sources if call.capability == _CONTAINER_STATS]:
                raise ValueNotGiven(  # which one it is may be decided by anything, the name comes from the list
                    f"`{step.call.name}` takes the name of a container from docker.ps, not from `{stats[0]}`: keep the "
                    f"names it chose in a set, then `for one in {step.call.device}.docker.ps(all=True): if one.name in chosen:`",
                    step.use.site.line,
                )
            raise ValueFromText("a container that docker.ps of that device did not return", step.use.site.line)

    @staticmethod
    def _gives_files(step: _Step) -> bool:
        return step.call.found.tool.view.full_path or step.call.capability in PRODUCERS

    def _made_by_pai(self, step: _Step) -> str:
        """``temp.send("x.md", laptop)`` sends what an earlier step wrote with ``temp.open("x.md", "w")``."""
        name = step.known.get("path")
        for earlier in reversed(self._steps.values()):
            if earlier.call.capability == CREATE_FILE and name is not None and earlier.known.get("path") == name:
                return earlier.id
        raise ScriptNotSupported("a file PAI holds is sent that no earlier step made", step.use.site.line)

    def _title(self, step: _Step) -> str:
        """What the user reads while it runs: when it runs, and what it does."""
        doing = self._doing(step)
        when = when_it_runs(
            self._program.tree,
            step.use.node,
            in_loop=step.in_loop,
            decided=bool(step.use.decided_by & self._made),
            room=STEP_TITLE_MAX_CHARS - len(doing),
        )
        return when + doing

    @staticmethod
    def _doing(step: _Step) -> str:
        """A value that is not known yet is left open."""
        doing = _TITLES.get(step.call.capability) or step.call.found.tool.doing or step.call.capability

        def value(place: re.Match[str]) -> str:
            known = step.known.get(place.group(1))
            text = " ".join(str(known).split()) if known is not None else "…"
            return text if len(text) <= _MAX_IN_TITLE else text[: _MAX_IN_TITLE - 1] + "…"

        return _PLACE_IN_TITLE.sub(value, doing)

    # -------------------------------------------------------------- loops

    def _fit_into_loop(self, step: _Step) -> None:
        """Refuse a loop whose calls have to take turns: all calls of a step are made before the next step starts."""
        line = step.use.site.line
        if step.effect is not CapabilityEffect.READS and not self._changing_loops:
            raise NotInALoop("something is changed in a loop", line)
        beside: dict[str, int] = {}
        for earlier in self._steps.values():
            both_read = CapabilityEffect.READS is step.effect is earlier.effect
            if both_read or not earlier.in_loop or not step.places & earlier.places:
                continue
            loops = self._loops.shared(earlier.use.node, step.use.node)
            # Every look has to be at something of its own round, and so has every change after another one.
            own = _targets(earlier if earlier.effect is CapabilityEffect.READS else step)
            if loops is None or (loops and not own) or not all(self._loops.differs(own, loop) for loop in loops):
                raise NotInALoop("calls in a loop that have to take turns", line)
            if loops:
                beside[earlier.id] = rounds_of(loops)
        if beside and step.task.script is not None:
            step.task.script = step.task.script.model_copy(update={"beside": beside})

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
        earlier = [
            other for other in self._steps.values() if _number(other.id) < _number(step.id) and not other.given
        ]
        script = step.task.script
        needed = frozenset({*script.reads, *script.decided_by}) if script is not None else frozenset[str]()
        worked = [other.id for other in earlier if _saves_what_is_lost(other, step, self._steps)]
        step.task.depends_on = [*step.task.depends_on, *(name for name in worked if name not in step.task.depends_on)]
        after = list(self._in_order(needed.difference(step.task.depends_on, self._program.given)))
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

    def _in_order(self, names: frozenset[str]) -> tuple[str, ...]:
        return tuple(sorted(names & self._made, key=_number))


def _scheduled_functions(program: Program) -> dict[ast.Call, ast.FunctionDef]:
    """Every ``@at(...)`` and ``@every(...)``, and the function below it."""
    return {
        decorator: node
        for node in ast.walk(program.tree)
        if isinstance(node, ast.FunctionDef)
        for decorator in node.decorator_list
        if isinstance(decorator, ast.Call)
    }


def _schedule_call(node: ast.Call, program: Program) -> UsedCall:
    """The line above a scheduled function as a call: its arguments are the time."""
    named = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}
    arguments = {**dict(zip(SCHEDULE_PARAMETERS, node.args, strict=False)), **named}
    return UsedCall(node, program.references[node.func].name, _SCHEDULE, SCHEDULE_CAPABILITY_ID, arguments, {})


def _title_of(function: ast.FunctionDef) -> str:
    """What a scheduled function does, in the words of its first line or of its name: ``check_logs`` -> Check logs."""
    words = (ast.get_docstring(function) or "").strip().partition("\n")[0] or function.name.replace("_", " ").strip()
    title = " ".join(words.split())[:_MAX_IN_TITLE].rstrip(" .") or function.name
    return title[0].upper() + title[1:]


def _form_of(step: _Step, decided: Sequence[str]) -> ScriptCallForm:
    if step.in_loop:
        return ScriptCallForm.EACH
    return ScriptCallForm.MAYBE if decided or not step.sure else ScriptCallForm.ONCE


def _targets(step: _Step) -> list[ast.expr]:
    """What a call works on, as the script writes it: its files and folders, or for any other tool all it is given."""
    capability = step.call.capability
    names = {part.name: part.target for part in step.call.found.tool.parameters}
    files = [
        node
        for name, node in step.call.arguments.items()
        if takes_file(capability, names.get(name, name)) or makes_path(capability, names.get(name, name))
    ]
    if files or not step.call.arguments:
        return files
    return [ast.Tuple(elts=list(step.call.arguments.values()), ctx=ast.Load())]


def _is_same(one: JsonValue, other: JsonValue) -> bool:
    return type(one) is type(other) and one == other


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
        if takes_file(capability, name):
            found.append((device, value.rstrip("/") if isinstance(value, str) else None))
    return found


def _may_be_same(one: tuple[str, str | None], other: tuple[str, str | None]) -> bool:
    (device, path), (other_device, other_path) = one, other
    if device != other_device:
        return False
    if path is None or other_path is None:
        return True
    return path == other_path or path.startswith(f"{other_path}/") or other_path.startswith(f"{path}/")

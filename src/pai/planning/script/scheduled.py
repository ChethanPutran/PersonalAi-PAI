"""A script that runs on a schedule, as it is stored (PAI-ORCH-045, 5.2).

What the user approves is the stored content itself: the text and the calls with their devices. Only the compiler makes
one. It hands it to the step that creates the schedule in the metadata of the task, where no model, agent or request can
put anything.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.common.enums.integrations import SERVER_TARGET
from pai.planning.models import TaskSpec
from pai.planning.script.record import ScriptRecord
from pai.planning.script.unattended import NOTIFICATION

#: The action of a schedule that runs a script. It is no capability: nothing can plan or call it.
SCRIPT_RUN = "script.run"
#: Key of a schedule's parameters that holds the script.
STORED_KEY = "_script"
#: Key of a task's metadata: the script its schedule is to run.
SCHEDULED_SCRIPT_KEY = "scheduled_script"
#: Key of the parameters of the step that makes the schedule: which script, for the log and to tell two steps apart.
DIGEST_KEY = "script"


class ScheduledScript(BaseModel):
    """One script with its steps, ready to run at any time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record: ScriptRecord
    tasks: list[dict[str, Any]] = Field(description="``TaskSpec.to_dict`` of each step")  # Any: JSON of a task

    @classmethod
    def of(
        cls, record: ScriptRecord, tasks: Sequence[TaskSpec], *, to_the_user: Collection[str] = ()
    ) -> ScheduledScript:
        """The script as it is stored. ``to_the_user``: notifications that go wherever the user is then, by step."""
        stored = [task.to_dict() for task in tasks]
        for task in stored:
            if task["id"] in to_the_user:
                task["preferred_device"] = None
        return cls.model_validate_json(
            cls(record=record.model_copy(update={"clock": record.clock.later()}), tasks=stored).model_dump_json()
        )

    @classmethod
    def stored_in(cls, parameters: Mapping[str, Any] | None) -> ScheduledScript:
        """The script in a schedule's parameters. Raises ``ValueError`` when there is none that can be read."""
        try:
            return cls.model_validate((parameters or {}).get(STORED_KEY))
        except ValidationError as err:
            raise ValueError("the stored script cannot be read") from err

    def parameters(self) -> dict[str, Any]:
        """What the schedule keeps."""
        return {STORED_KEY: self.model_dump(mode="json")}

    def steps(self) -> list[TaskSpec]:
        """The steps, new ones for each run."""
        return [TaskSpec.from_dict(task) for task in self.tasks]


class ShownStep(BaseModel):
    """One step of a scheduled script, as the user reads it before approving."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    device: str | None = Field(description="Where it runs; PAI itself is ``self``. None: wherever the user is then")
    open: dict[str, str] = Field(description="What each run works out, as the script writes it, by parameter")
    uses: list[int] = Field(description="Numbers of the steps whose results it uses, from 1")


class ShownScript(BaseModel):
    """A scheduled script as the API gives it in place of its stored parameters."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: list[ShownStep]
    script: str

    @classmethod
    def of(cls, stored: ScheduledScript) -> ShownScript:
        """What ``stored`` does, step by step, and its text."""
        steps = stored.steps()
        number = {step.id: at for at, step in enumerate(steps, 1)}
        return cls(steps=[_shown(step, number) for step in steps], script=stored.record.text)


def _shown(step: TaskSpec, number: Mapping[str, int]) -> ShownStep:
    call = step.script
    return ShownStep(
        title=step.title,
        device=step.preferred_device or (None if step.capability == NOTIFICATION else SERVER_TARGET),
        open=dict(call.computed) if call is not None else {},
        uses=[number[one] for one in (call.reads if call is not None else ()) if one in number],
    )


def readable(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters of a scheduled script as they are shown: what it does, and the script itself."""
    try:
        script = ScheduledScript.stored_in(parameters)
    except ValueError:
        return {}
    return ShownScript.of(script).model_dump(mode="json")

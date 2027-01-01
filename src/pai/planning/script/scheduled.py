"""A script that runs on a schedule, as it is stored (PAI-ORCH-045, 5.2).

What the user approves is the stored content itself: the text and the calls with their devices. Only the compiler makes
one. It hands it to the step that creates the schedule in the metadata of the task, where no model, agent or request can
put anything.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.planning.models import TaskSpec
from pai.planning.script.record import ScriptRecord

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


def readable(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters of a scheduled script as they are shown: what it does, and the script itself."""
    try:
        script = ScheduledScript.stored_in(parameters)
    except ValueError:
        return {}
    return {"steps": [step.title for step in script.steps()], "script": script.record.text}

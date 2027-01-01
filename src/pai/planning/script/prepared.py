"""What the scheduler and a script tell each other about a step (PAI-ORCH-044, section 6.1).

Light on purpose: the scheduler imports this and not the script package's interpreter.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from pai.tasks.failure import FailureClass

if TYPE_CHECKING:
    from pai.planning.models import TaskSpec


class StepOutcome(BaseModel):
    """How a step of the plan ended. A step that was not needed has none."""

    model_config = ConfigDict(frozen=True)

    capability: str
    output: Any = None  # Any: what the capability returned
    error: str | None = Field(default=None, description="Why there is no result: it failed, was declined or skipped")
    device_id: str | None = Field(default=None, description="The device it ran on")
    untrusted: bool = Field(default=False, description="Its result may hold text an outsider wrote")


@dataclass(frozen=True, slots=True)
class NotNeeded:
    """The script does not come to this step."""


@dataclass(frozen=True, slots=True)
class Blocked:
    """The step needs the result of a step that has none: it failed, was declined or skipped."""

    step: str


@dataclass(frozen=True, slots=True)
class NotYet:
    """The step needs the result of a step that has not ended, which the compiler did not see."""

    step: str
    problem: ScriptStepError  # what is wrong if that step cannot be waited for


@dataclass(frozen=True, slots=True)
class Ready:
    """The step can start, with these parameters in place of the ones that were open."""

    parameters: dict[str, JsonValue] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)  # Any: marks other parts of PAI read
    records: list[dict[str, Any]] = field(default_factory=list)  # Any: what a trace may show of each value


Prepared = NotNeeded | Blocked | NotYet | Ready


class ScriptStepError(ValueError):
    """A step of a script cannot start. The text names the line and never a value."""

    failure = FailureClass.PLAN_ERROR

    def __init__(self, code: str, line: int, text: str) -> None:
        """``code`` is stable, for the trace and the user's message."""
        super().__init__(f"{code}: line {line} of the script: {text}")
        self.code = code


class PreparesSteps(Protocol):
    """What the scheduler needs from the script of a plan."""

    async def prepare(self, task: TaskSpec, outcomes: Mapping[str, StepOutcome]) -> Prepared:
        """Whether ``task`` is needed, and the values of its open parameters. Raises ``ScriptStepError``."""

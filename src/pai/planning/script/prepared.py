"""What the scheduler and a script tell each other about a step (PAI-ORCH-044, section 6.1).

Light on purpose: the scheduler imports this and not the script package's interpreter.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from pai.planning.foreach import ForeachItemResult, ForeachResult
from pai.tasks.failure import FailureClass

if TYPE_CHECKING:
    from pai.orchestration.execution_context import ExecutionContext
    from pai.planning.models import TaskSpec
    from pai.tasks.models import TaskResult


#: Metadata of one round of a step in a loop (set by the scheduler): ``{"parent", "index", "of"}``. Unlike an item of
#: ``foreach``, a round may ask the user.
SCRIPT_ROUND_KEY = "script_round"
#: Metadata of a call the script makes inside ``try``: what to do when it fails is written there, so PAI does not.
IN_TRY_KEY = "in_try"


class StepOutcome(BaseModel):
    """How a step of the plan ended. A step that was not needed has none."""

    model_config = ConfigDict(frozen=True)

    capability: str
    output: Any = None  # Any: what the capability returned
    error: str | None = Field(default=None, description="Why there is no result: it failed, was declined or skipped")
    device_id: str | None = Field(default=None, description="The device it ran on")
    untrusted: bool = Field(default=False, description="Its result may hold text an outsider wrote")
    rounds: ForeachResult | None = Field(default=None, description="Of a step in a loop: how each round ended")

    def round(self, key: tuple[int, ...]) -> ForeachItemResult | None:
        """One round of a step in a loop, ``None`` when it was not made."""
        return next((one for one in (self.rounds.results if self.rounds else ()) if one.round == key), None)

    def outputs(self) -> Iterator[Any]:  # Any: what the capability returned
        """Every result there is: one, or one per round that worked."""
        if self.rounds is not None:
            yield from (one.output for one in self.rounds.results if one.ok)
        elif self.error is None:
            yield self.output

    @property
    def has_gaps(self) -> bool:
        """Whether a step in a loop worked, but not in every round."""
        return self.error is None and self.rounds is not None and self.rounds.failed > 0


def outcomes_of(
    prior: Mapping[str, Mapping[str, Any]], untrusted: Iterable[str] = ()
) -> dict[str, StepOutcome]:
    """Results of earlier plans (``stage_refs``) the way a script gets them. ``untrusted``: labels of tainted ones."""
    tainted = set(untrusted)
    return {
        label: StepOutcome(
            capability=str(one.get("capability") or ""),
            output=one["output"],
            device_id=one.get("device_id"),
            untrusted=label in tainted,
        )
        for label, one in prior.items()
        if "output" in one
    }


class ScriptRunLimits(BaseModel):
    """How much the loops of one plan may do (``security.authorization.script_*``)."""

    model_config = ConfigDict(frozen=True)

    max_loops: int = Field(default=10, ge=1, description="Steps in loops one plan may have")
    max_calls: int = Field(default=100, ge=1, description="Calls the loops of one run may make together")
    max_concurrency: int = Field(default=4, ge=1, description="Rounds of one step running at once")
    max_changing_rounds: int = Field(default=20, ge=1, description="Rounds of one step that changes something")

    @classmethod
    def from_config(cls, authorization: Any) -> ScriptRunLimits:  # Any: pai.config is not imported here
        """The limits from a ``security.authorization`` config object."""
        return cls(
            max_loops=authorization.script_max_loops,
            max_calls=authorization.script_max_calls,
            max_concurrency=authorization.foreach_max_concurrency,
            max_changing_rounds=authorization.foreach_max_items,
        )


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
    asks_again: tuple[str, ...] = ()  # parameters no earlier approval covers, also with taint tracking switched off


@dataclass(frozen=True, slots=True)
class Round:
    """One round of a step in a loop: it can start, or why it cannot."""

    key: tuple[int, ...]
    start: Ready | Blocked | ScriptStepError


@dataclass(frozen=True, slots=True)
class Rounds:
    """The step is in a loop: it runs once for each of these, in this order."""

    rounds: list[Round]


Prepared = NotNeeded | Blocked | NotYet | Ready | Rounds


class ScriptStepError(ValueError):
    """A step of a script cannot start. The text names the line and never a value."""

    failure = FailureClass.PLAN_ERROR

    def __init__(self, code: str, line: int, text: str) -> None:
        """``code`` is stable, for the trace and the user's message."""
        super().__init__(f"{code}: line {line} of the script: {text}")
        self.code = code


class KnowsCalls(Protocol):
    """What the scheduler needs from the record of the calls a request made (``script/calls.py``)."""

    @property
    def goes_on(self) -> bool:
        """Whether the script that runs follows another one."""

    def take(self, spec: TaskSpec) -> TaskResult | None:
        """The result of a call that need not be made, ``None`` when it has to be made."""

    def keep(self, spec: TaskSpec, result: TaskResult) -> None:
        """A call was made and ended."""

    def keep_error(self, spec: TaskSpec, error: Exception) -> None:
        """A call was refused or broke."""


class PreparesSteps(Protocol):
    """What the scheduler needs from the script of a plan."""

    @property
    def given(self) -> Mapping[str, str]:
        """Steps that are none of this plan: results of earlier plans the script uses, by their label there."""

    def for_trace(self) -> dict[str, Any]:  # Any: JSON
        """The script as the admin panel shows it: its lines, and where the call of each step stands."""

    async def prepare(self, task: TaskSpec, outcomes: Mapping[str, StepOutcome]) -> Prepared:
        """Whether ``task`` is needed, and the values of its open parameters. Raises ``ScriptStepError``."""


class RunsSteps(Protocol):
    """Runs one step of a plan to its end, as the task manager does."""

    async def run(self, task_spec: TaskSpec, context: ExecutionContext, wait: bool = True) -> TaskResult | None:
        """Run it. A step that is refused raises or returns a result without success."""

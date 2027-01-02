"""Step repair: which failed step may be corrected while its plan runs, and what the model may answer (PAI-ORCH-039).

Every rule here is checked by code; the model has no say in them. Pure functions and models: no I/O and no model call.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.common.enums.permission import Origin, RiskLevel
from pai.planning.explore import ATTENDED, MAX_PARALLEL_LOOKS, Look, first_json_object
from pai.planning.foreach import FOREACH_CHILD_KEY
from pai.planning.goal_decomposer import DESTRUCTIVE_PARAMETERS
from pai.planning.models import TaskSpec
from pai.planning.recovery import REPLAN_STAGE_BASE
from pai.planning.script.prepared import SCRIPT_ROUND_KEY
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.security.risk.registry import classify_risk
from pai.tasks.failure import FailureClass

if TYPE_CHECKING:
    from pai.orchestration.execution_context import ExecutionContext
    from pai.tasks.models import TaskResult

#: Failures where the call was refused before it did anything.
_BEFORE_THE_ACTION = frozenset({FailureClass.INVALID_INPUT, FailureClass.MISSING_DEPENDENCY})
_TOO_RISKY = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})
MAX_NOTE_CHARS = 300


class RepairsSteps(Protocol):
    """What the scheduler asks when a step of a plan failed. ``orchestration/step_repair.py`` implements it."""

    async def repair(
        self,
        spec: TaskSpec,
        result: TaskResult,
        context: ExecutionContext,
        *,
        depends: Mapping[str, Any],
        unfinished: Sequence[TaskSpec],
    ) -> TaskResult | None:
        """The result of the corrected call, or None to keep ``result``. Never raises for a model or a tool that
        fails."""


class RepairRefusal(StrEnum):
    """Why a failed step is left as it is."""

    FAILURE_CLASS = "failure_class"  # not a wrong value of the call, or the action may have taken effect
    UNATTENDED = "unattended"  # nobody is there to answer an approval
    SKILL = "skill"  # the step is the user's own
    REPLACEMENT = "replacement"  # repairs do not stack
    ONE_OF_MANY = "one_of_many"  # a `foreach` item or a round of a loop: a visible gap already
    HANDLED = "handled"  # the script says what to do when it fails
    RISK = "risk"  # HIGH risk, hard to undo, or an approval that is pinned to its parameters
    DESTRUCTIVE = "destructive"  # what to delete, move or overwrite is never chosen after a failure


class RepairEnd(StrEnum):
    """What the repair of one step came to."""

    REPAIRED = "repaired"
    GAVE_UP = "gave_up"  # the model found nothing to change
    LIMIT = "limit"  # tries, answers or time used up
    DENIED = "denied"  # a person, a policy or a device said no
    UNUSABLE = "unusable"  # the model failed or answered nothing usable
    CANCELLED = "cancelled"


class RepairLimits(BaseModel):
    """Budgets of step repair (``orchestration.step_repair_*``)."""

    model_config = ConfigDict(frozen=True)

    max_tries: int = Field(default=3, ge=1)  # corrected calls per step
    max_answers: int = Field(default=6, ge=1)  # model answers per step
    max_seconds: float = Field(default=60.0, gt=0)  # working time per request; waiting for an approval does not count
    max_steps: int = Field(default=3, ge=1)  # steps repaired per request


class RepairBudget(BaseModel):
    """What one request has left. Shared by all its steps."""

    limits: RepairLimits
    steps: int = 0
    worked_seconds: float = 0.0

    @property
    def seconds_left(self) -> float:
        return max(0.0, self.limits.max_seconds - self.worked_seconds)

    def take_step(self) -> bool:
        """Start the repair of one more step, if the request still may."""
        if self.steps >= self.limits.max_steps or self.seconds_left <= 0:
            return False
        self.steps += 1
        return True


class RepairReply(BaseModel):
    """One answer of the model: looks to run, all parameters of the corrected call, or giving up."""

    model_config = ConfigDict(extra="ignore")

    looks: list[Look] = Field(default_factory=list)
    retry: dict[str, Any] | None = None
    give_up: bool = False
    note: str = ""  # why; untrusted


class RepairReplyError(ValueError):
    """The model's answer is not one of the shapes above. The text is shown to the model."""


def parse_repair_reply(text: str) -> RepairReply:
    """The model's answer, checked. Raises ``RepairReplyError`` in words the model can act on."""
    try:
        reply = RepairReply.model_validate(first_json_object(text))
    except ValidationError as err:
        raise RepairReplyError("; ".join(f"{e['loc']}: {e['msg']}" for e in err.errors()[:3])) from err
    except ValueError as err:
        raise RepairReplyError(str(err)) from err
    if sum((bool(reply.looks), reply.retry is not None, reply.give_up)) != 1:
        raise RepairReplyError('give exactly one of "looks", "retry" or "give_up"')
    if len(reply.looks) > MAX_PARALLEL_LOOKS:
        raise RepairReplyError(f"at most {MAX_PARALLEL_LOOKS} looks at once")
    return reply.model_copy(update={"note": " ".join(reply.note.split())[:MAX_NOTE_CHARS]})


def repair_refusal(
    spec: TaskSpec, failure: FailureClass, *, origin: Origin | None, stage: int = 1, skill_run: bool = False
) -> RepairRefusal | None:
    """Why this failed step must not be repaired, or None when it may be.

    The rules look at one step only: a denied step elsewhere in the plan does not stop the repair of this one.
    """
    capability = spec.capability or ""
    effect = effect_of(capability, spec.parameters)
    reading_did_not_verify = failure is FailureClass.VERIFICATION_FAILED and effect is CapabilityEffect.READS
    if failure not in _BEFORE_THE_ACTION and not reading_did_not_verify:
        return RepairRefusal.FAILURE_CLASS
    if origin not in ATTENDED:
        return RepairRefusal.UNATTENDED
    if skill_run:
        return RepairRefusal.SKILL
    if stage >= REPLAN_STAGE_BASE:
        return RepairRefusal.REPLACEMENT
    marks = spec.metadata or {}
    if spec.foreach is not None or FOREACH_CHILD_KEY in marks or SCRIPT_ROUND_KEY in marks:
        return RepairRefusal.ONE_OF_MANY
    if spec.script is not None and spec.script.in_try:
        return RepairRefusal.HANDLED
    if capability in DESTRUCTIVE_PARAMETERS:
        return RepairRefusal.DESTRUCTIVE
    # Hard to undo includes typing and clicking on a device, and every capability the table does not know.
    if (
        capability in BOUND_PARAMETERS
        or classify_risk(capability) in _TOO_RISKY
        or effect is CapabilityEffect.HARD_TO_UNDO
    ):
        return RepairRefusal.RISK
    return None


def changed_parameters(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Names of the parameters the corrected call gives another value, adds or leaves out."""
    return sorted(k for k in {*old, *new} if old.get(k) != new.get(k))


def invented_values(old: Mapping[str, Any], new: Mapping[str, Any], *, goal: str, evidence: str) -> list[str]:
    """Parameters whose value the user wrote and the model replaced with one that nothing showed.

    A value the user gave literally may only become one that a look or the failure text contains; otherwise a wrong
    address would be "repaired" into an invented one. ``evidence`` is that text.
    """
    asked, seen = goal.casefold(), evidence.casefold()
    return [
        name
        for name in changed_parameters(old, new)
        if isinstance(was := old.get(name), str)
        and was.strip()
        and was.casefold() in asked
        and str(new.get(name) or "").casefold() not in {"", was.casefold()}
        and not _was_shown(str(new.get(name)).casefold(), seen)
    ]


def _was_shown(value: str, evidence: str) -> bool:
    """A listing gives a folder once and then bare names: a path counts as shown when its folder and its name were."""
    folder, _, name = value.rpartition("/")
    return value in evidence or bool(folder and name and folder in evidence and name in evidence)

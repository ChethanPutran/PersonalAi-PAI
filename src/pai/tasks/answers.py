"""What happens when a user answers a step that waits for approval, alone (``/tasks/{id}/confirm``, ``/deny``) or
together with others (``/approvals/{group_id}``, PAI-ORCH-045, section 4.2).

Every answer is a click of the signed-in owner. Nothing here is called by a model, a schedule or an agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pai.common.enums.permission import ConsentScope
from pai.security.consent.models import ConsentError, ConsentGrant, GrantRequest
from pai.tasks.approval_groups import ApprovalGroup, ApprovalItem, still_waits
from pai.tasks.lifecycle import InvalidTaskTransition
from pai.tasks.models import CONFIRMATION_DENIED, Task, TaskStatus
from pai.tasks.store import TaskNotFoundError

if TYPE_CHECKING:
    from pai.orchestration.orchestrator import TaskOrchestrator

#: No plan has that many steps waiting; a longer answer is not one of a client.
_MAX_ANSWERED = 200
NOT_WAITING = "not_waiting"


@dataclass(frozen=True, slots=True)
class Confirmed:
    """What an approval led to."""

    task: Task
    runs: bool = True  # False: the user allowed other places only, so the step itself was declined
    grant: ConsentGrant | None = None
    agent_tools: list[str] = field(default_factory=list)


class GroupAnswer(BaseModel):
    """Body of ``POST /approvals/{group_id}``. What it does not name stays waiting."""

    model_config = ConfigDict(extra="forbid")

    approve: list[str] = Field(default_factory=list, max_length=_MAX_ANSWERED, description="Ids of steps that may run")
    decline: list[str] = Field(default_factory=list, max_length=_MAX_ANSWERED, description="Ids of steps that may not")

    @model_validator(mode="after")
    def _one_answer_each(self) -> Self:
        named = [*self.approve, *self.decline]
        if not named:
            raise ValueError("name at least one step")
        if len(named) != len(set(named)):
            raise ValueError("a step is named twice")
        return self


class ItemOutcome(StrEnum):
    """What became of one step of a group."""

    APPROVED = "approved"
    DECLINED = "declined"
    NOT_ANSWERED = "not_answered"  # it does not wait any more, or for something else


class ItemAnswer(BaseModel):
    """The result for one step that the answer named."""

    task_id: str
    outcome: ItemOutcome
    code: str | None = None
    message: str | None = None


class GroupAnswered(BaseModel):
    """Answer of ``POST /approvals/{group_id}``."""

    group_id: str
    results: list[ItemAnswer]


class Answers:
    """Does what the signed-in user says about steps that wait for them."""

    def __init__(self, orchestrator: TaskOrchestrator) -> None:
        self._orchestrator = orchestrator
        self._tasks = orchestrator.task_manager

    async def task_of(self, task_id: str, user_id: str) -> Task:
        """A task of this user.

        Raises:
            TaskNotFoundError: There is none, or it belongs to somebody else: a caller cannot tell the two apart.
        """
        task = await self._tasks.get(task_id)
        if task is None or not task.user_id or task.user_id != user_id:
            raise TaskNotFoundError(task_id)
        return task

    async def confirm(self, task: Task, user_id: str, request: GrantRequest) -> Confirmed:
        """Let ``task`` run, and remember the approval if the request and the server's rules say so.

        Raises:
            ConsentError: The task does not wait for approval, or the server does not allow this answer.
        """
        if task.status is not TaskStatus.PAUSED or task.confirmation is None:
            raise ConsentError(
                "invalid_state", f"Task is {task.status.value} and is not waiting for confirmation.", status=409
            )
        if request.agent_tools and request.scope != ConsentScope.SESSION:
            raise ConsentError(
                "agent_tools_need_session", "approving an agent's tools together is for this session only"
            )
        if task.confirmation.places and request.scope != ConsentScope.ONCE:
            raise ConsentError("scope_not_allowed", "what a script reads is approved for this run only")
        if request.places is not None and not self._may_read(task, user_id, request.places):
            return Confirmed(task=await self._tasks.cancel(task.id, reason=CONFIRMATION_DENIED), runs=False)
        security = self._orchestrator.security_manager
        grant = await security.grant_from_confirmation(task, user_id=user_id, request=request)
        agent_tools: list[str] = []
        if request.agent_tools and grant is not None:
            agent_tools = await self._orchestrator.grant_agent_tools(task, user_id=user_id)
        return Confirmed(task=await self._tasks.resume(task.id), grant=grant, agent_tools=agent_tools)

    async def deny(self, task: Task) -> None:
        """End ``task``; it did nothing."""
        if task.confirmation is not None and task.confirmation.places:
            self._tasks.reading.answer(task, ())  # the question named them all, so "no" is the answer for all
        await self._tasks.cancel(task.id, reason=CONFIRMATION_DENIED)

    async def answer_group(self, group_id: str, user_id: str, answer: GroupAnswer) -> GroupAnswered:
        """Answer several steps that wait, each for this run only. Each is checked again: still waiting, and for the
        same action on the same device with the same parameters.

        Raises:
            KeyError: No open group of this user has the id.
            GroupNotOpenError: Another answer came first.
            ConsentError: A step that is not in the group is named. Then nothing was answered.
        """
        with self._tasks.groups.answering(group_id, user_id) as group:
            items = {item.task_id: item for item in group.items}
            if unknown := {*answer.approve, *answer.decline} - set(items):
                raise ConsentError("not_in_group", f"not in this question: {sorted(unknown)}")
            # Declined first: nothing starts to run before every "no" counts.
            results = [await self._answer_item(items[one], user_id, approve=False) for one in answer.decline]
            results += [await self._answer_item(items[one], user_id, approve=True) for one in _in_order(group, answer)]
        return GroupAnswered(group_id=group_id, results=results)

    async def _answer_item(self, item: ApprovalItem, user_id: str, *, approve: bool) -> ItemAnswer:
        """One step of a group. A step that cannot be answered any more does not stop the others."""
        try:
            task = await self.task_of(item.task_id, user_id)
            if not still_waits(task, item):
                return _left(item, NOT_WAITING, "It is not waiting for this answer any more.")
            if approve:
                await self.confirm(task, user_id, GrantRequest())
            else:
                await self.deny(task)
            self._tasks.groups.answered(task)
        except TaskNotFoundError:
            return _left(item, NOT_WAITING, "It is not waiting for this answer any more.")
        except ConsentError as exc:
            return _left(item, exc.code, exc.message)
        except InvalidTaskTransition as exc:
            logger.info("approval group: {} could not be answered: {}", item.task_id, exc)
            return _left(item, NOT_WAITING, str(exc))
        return ItemAnswer(task_id=item.task_id, outcome=ItemOutcome.APPROVED if approve else ItemOutcome.DECLINED)

    def _may_read(self, task: Task, user_id: str, places: list[str]) -> bool:
        """Keep which places of its question the user allows. Returns whether the asking step itself may read.

        Raises:
            ConsentError: The question had no places, or not these.
        """
        if task.confirmation is None or not task.confirmation.places:
            raise ConsentError("no_places", "this question is about one action")
        try:
            may_read = self._tasks.reading.answer(task, places)
        except ValueError as err:
            raise ConsentError("unknown_place", str(err)) from err
        self._orchestrator.security_manager.audit_read_places(task, user_id=user_id, allowed=places)
        return may_read


def _in_order(group: ApprovalGroup, answer: GroupAnswer) -> list[str]:
    """The approved steps in the order of the question, whatever order the client sent."""
    approved = set(answer.approve)
    return [item.task_id for item in group.items if item.task_id in approved]


def _left(item: ApprovalItem, code: str, message: str) -> ItemAnswer:
    return ItemAnswer(task_id=item.task_id, outcome=ItemOutcome.NOT_ANSWERED, code=code, message=message)


__all__ = ["Answers", "Confirmed", "GroupAnswer", "GroupAnswered", "ItemAnswer", "ItemOutcome"]

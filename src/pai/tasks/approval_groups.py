"""One question for several steps of a script that wait for the user (PAI-ORCH-045, section 4.2).

As soon as every step that runs waits for an approval, the waiting ones are put in one group, which a client shows as
one question. A group is only a view: each step still waits for itself (``TaskManager._confirm_gate``) and can be
answered by itself. Nothing here approves anything; ``tasks/answers.py`` does what the user says for each step.

Groups live in memory while their plan runs. After a restart every step asks by itself again.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from pai.event_bus.events import EventType
from pai.planning.models import TaskSpec
from pai.security.consent.binding import DEFAULT_BINDING
from pai.security.consent.models import ConfirmationInfo
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.tasks.models import Task, TaskStatus
from pai.tasks.step_turn import StepTurn
from pai_trace.tracer import current_trace_id, get_tracer

#: Metadata of a step whose plan may ask in groups: the id of the run. It is random and known only here.
GROUPS_KEY = "approval_run"
#: How often one plan may ask for several steps together. After that many answers a new question fails its step.
MAX_GROUPS = 3
#: The text a step fails with after that.
TOO_MANY_QUESTIONS = (
    f"too_many_questions: this request already asked {MAX_GROUPS} times for several steps together; ask for the rest "
    "in a new message"
)
_MIN_ITEMS = 2
_ALONE_IDS = frozenset({"shell.exec", "process.kill", "screen.capture"})
_ALONE_FAMILIES = ("input.", "keyboard.", "mouse.", "computer.")
#: Tells the clients of a user something. ``Any``: the JSON of an ``ApprovalGroup``.
Emit = Callable[[EventType, dict[str, Any]], None]


class ApprovalGroupStatus(StrEnum):
    """Whether the question is still open."""

    OPEN = "open"
    ANSWERED = "answered"
    EXPIRED = "expired"  # nobody waits for it any more, or another group took its place


class ApprovalItem(BaseModel):
    """One step that waits."""

    task_id: str
    title: str = Field(description="What the step does and when: `For each file: Deleting a file`")
    confirmation: ConfirmationInfo = Field(description="Exactly what the question about this one step shows")
    parameters_hash: str = Field(description="Of the action, its device and its parameters")
    alone: bool = Field(description="Hard to undo, reaches other people, or unknown: clients show it on its own line")


class ApprovalGroup(BaseModel):
    """Steps of one plan that wait for the user at the same time, those that are ``alone`` first."""

    id: str
    request_id: str
    user_id: str
    session_id: str | None = None
    requested_by_device: str | None = Field(default=None, description="Only this device shows the question, if set")
    status: ApprovalGroupStatus = ApprovalGroupStatus.OPEN
    items: list[ApprovalItem]


class GroupNotOpenError(Exception):
    """The group was answered already, or its plan is over."""


def asks_alone(capability: str) -> bool:
    """Whether each call needs its own question (section 4.4): commands, ending a process, looking at a screen and
    acting on it."""
    return capability in _ALONE_IDS or capability.startswith(_ALONE_FAMILIES)


def may_share_a_question(task: Task, *, admin_asks: bool) -> bool:
    """Whether the step may be approved together with others. What a script reads has its own question
    (``tasks/reading.py``), and a plugin that an admin wants to ask each time asks each time."""
    info = task.confirmation
    return info is not None and not info.places and not admin_asks and not asks_alone(task.capability or "")


def action_hash(task: Task) -> str:
    """What an approval of ``task`` is for: the action, the device and every parameter."""
    action = {"capability": task.capability, "device_id": task.device_id, "parameters": task.parameters}
    return DEFAULT_BINDING.hash_of(action)


def still_waits(task: Task, item: ApprovalItem) -> bool:
    """Whether ``task`` waits for exactly the answer to ``item``."""
    return (
        task.status is TaskStatus.PAUSED and task.confirmation is not None and action_hash(task) == item.parameters_hash
    )


@dataclass(slots=True)
class _Run:
    """The steps of one plan: which of them could still do something without the user, and which ask."""

    id: str
    request_id: str
    user_id: str
    trace_id: str | None
    order: dict[str, int]  # step -> its place in the script
    busy: set[str] = field(default_factory=set)
    rounds: dict[str, set[str]] = field(default_factory=dict)  # step in a loop -> its rounds that are not over
    round_of: dict[str, int] = field(default_factory=dict)  # round -> its number
    turns: dict[str, StepTurn] = field(default_factory=dict)
    asking: dict[str, ApprovalItem | None] = field(default_factory=dict)  # None: it is never in a group
    first: Task | None = None  # any step: says where the question is shown
    group: ApprovalGroup | None = None
    opened_at: float = 0.0
    answered: int = 0
    being_answered: bool = False

    def waiting(self) -> list[ApprovalItem]:
        """What may be asked about together: what is hard to undo first, otherwise in the order of the script."""
        found = [(step, item) for step, item in self.asking.items() if item is not None]
        found.sort(key=lambda one: (not one[1].alone, self.order.get(one[0], 0), self.round_of.get(one[0], 0)))
        return [item for _, item in found]

    def wake(self, step: str) -> None:
        """``step`` can go on by itself, until the scheduler says that it is over."""
        if step in self.turns:
            self.busy.add(step)


class PlanSteps:
    """What the scheduler tells about the steps of one plan, by the ids they have in the plan."""

    def __init__(self, groups: ApprovalGroups, run: _Run) -> None:
        self._groups, self._run = groups, run

    def begin(self, step: str) -> None:
        """``step`` was started."""
        self._run.busy.add(step)

    def end(self, step: str) -> None:
        """``step`` is over. Call ``settle`` when what comes after it was started."""
        self._run.busy.discard(step)

    def split(self, step: str, rounds: Iterable[str]) -> None:
        """``step`` runs as these rounds and does nothing itself until the last one is over."""
        every = list(rounds)
        if every:
            self._run.rounds[step] = set(every)
            self._run.order.update(dict.fromkeys(every, self._run.order.get(step, 0)))
            self._run.round_of.update({one: number for number, one in enumerate(every)})
            self._run.busy.update(every)
            self._run.busy.discard(step)

    def end_round(self, step: str, one: str) -> None:
        """Round ``one`` of ``step`` is over."""
        left = self._run.rounds[step]
        left.discard(one)
        if not left:
            self._run.busy.add(step)  # before the round ends, so that nothing looks finished in between
        self._run.busy.discard(one)
        self.settle()

    @contextmanager
    def turn(self, step: str, turn: StepTurn) -> Iterator[None]:
        """While this is open, ``step`` holds ``turn`` and gives it back whenever it only waits."""
        self._run.turns[step] = turn
        try:
            yield
        finally:
            del self._run.turns[step]

    def settle(self) -> None:
        """Ask for several steps together if nothing else goes on."""
        self._groups.look(self._run)


class ApprovalGroups:
    """The open groups of the plans that run now."""

    def __init__(self, emit: Emit) -> None:
        self._emit = emit
        self._runs: dict[str, _Run] = {}

    # ------------------------------------------------------------------ the plan
    @contextmanager
    def of_plan(self, user_id: str, request_id: str, tasks: Iterable[TaskSpec]) -> Iterator[PlanSteps]:
        """While this is open, the steps of one plan are asked about together."""
        every = list(tasks)
        run = _Run(
            id=uuid.uuid4().hex,
            request_id=request_id,
            user_id=user_id,
            trace_id=current_trace_id(),
            order={task.id: number for number, task in enumerate(every)},
        )
        self._runs[run.id] = run
        for task in every:
            task.metadata = {**(task.metadata or {}), GROUPS_KEY: run.id}
        try:
            yield PlanSteps(self, run)
        finally:
            del self._runs[run.id]
            self._close(run, ApprovalGroupStatus.EXPIRED)

    # ------------------------------------------------------------------ one step
    def may_ask(self, task: Task, *, admin_asks: bool) -> bool:
        """Whether the plan of ``task`` may still ask for it. False after ``MAX_GROUPS`` answers."""
        run = self._run_of(task)
        return run is None or run.answered < MAX_GROUPS or not may_share_a_question(task, admin_asks=admin_asks)

    def is_further_round(self, task: Task) -> bool:
        """Whether an earlier round of the same loop asks at the same time, so that its user knows already."""
        run = self._run_of(task)
        return run is not None and run.round_of.get(task.spec_id or "", 0) > 0

    @asynccontextmanager
    async def asking(self, task: Task, *, shared: bool) -> AsyncIterator[None]:
        """While this is open, ``task`` waits for the user; its question was sent already.

        ``shared``: it may be asked about together with others, and gives its places back so that they can ask too. A
        step that asks alone keeps them: only a few such questions are open at once."""
        run, step = self._run_of(task), task.spec_id or ""
        if run is None:
            yield
            return
        run.first = run.first or task
        run.asking[step] = _item(task) if shared else None
        run.busy.discard(step)
        try:
            if shared and step in run.turns:
                await run.turns[step].give_back()
            self.look(run)
            yield
        finally:
            del run.asking[step]
            run.wake(step)
            self.look(run)

    @asynccontextmanager
    async def standing_by(self, task: Task) -> AsyncIterator[None]:
        """While this is open, ``task`` waits for the answer to the question of another step."""
        run, step = self._run_of(task), task.spec_id or ""
        if run is None or step not in run.turns:
            yield
            return
        await self._rest(run, step)
        try:
            yield
        finally:
            run.wake(step)
        await run.turns[step].take()

    async def go_on(self, task: Task) -> None:
        """Wait until ``task`` may act: in the order of the script, with its places. Call it after the gate."""
        run, step = self._run_of(task), task.spec_id or ""
        turn = run.turns.get(step) if run is not None else None
        if run is None or turn is None:
            return
        if not all(before.is_set() for before in turn.after):
            await self._rest(run, step)
            try:
                for before in turn.after:
                    await before.wait()
            finally:
                run.wake(step)
        await turn.take()

    # ------------------------------------------------------------------ the answer
    def open_for(self, user_id: str) -> list[ApprovalGroup]:
        """The open groups of a user, without the steps that were answered by themselves."""
        found: list[ApprovalGroup] = []
        for run in self._runs.values():
            if run.user_id != user_id or run.group is None or run.being_answered:
                continue
            waiting = {item.task_id for item in run.waiting()}
            items = [item for item in run.group.items if item.task_id in waiting]
            found.append(run.group.model_copy(update={"items": items}))
        return found

    @contextmanager
    def answering(self, group_id: str, user_id: str) -> Iterator[ApprovalGroup]:
        """Take a group to answer it. It is closed from here on, and no other is made before the answer is complete.

        Raises:
            KeyError: No open group of this user has the id.
            GroupNotOpenError: It is being answered right now.
        """
        run = next((r for r in self._runs.values() if r.group is not None and r.group.id == group_id), None)
        if run is None or run.group is None or run.user_id != user_id:
            raise KeyError(group_id)
        if run.being_answered:
            raise GroupNotOpenError(group_id)
        run.being_answered = True
        try:
            yield run.group
        except BaseException:
            run.being_answered = False
            raise
        run.being_answered = False
        run.answered += 1
        self._close(run, ApprovalGroupStatus.ANSWERED)
        self.look(run)

    def answered(self, task: Task) -> None:
        """``task`` has its answer: it goes on, even if it did not notice yet, and is in no other question."""
        run, step = self._run_of(task), task.spec_id or ""
        if run is not None and step in run.asking:
            run.asking[step] = None
            run.wake(step)

    # ------------------------------------------------------------------ inside
    def look(self, run: _Run) -> None:
        """Open a group when every step that runs waits for the user, and close one that nobody waits for."""
        if run.being_answered or run.id not in self._runs:
            return
        waiting = run.waiting()
        ids = {item.task_id for item in waiting}
        shown = {item.task_id for item in run.group.items} if run.group is not None else set[str]()
        if shown and not shown & ids:  # each was answered by itself
            self._close(run, ApprovalGroupStatus.EXPIRED)
        if run.busy or len(waiting) < _MIN_ITEMS or ids <= shown or run.first is None:
            return
        self._close(run, ApprovalGroupStatus.EXPIRED)
        run.group = ApprovalGroup(
            id=uuid.uuid4().hex,
            request_id=run.request_id,
            user_id=run.user_id,
            session_id=run.first.session_id,
            requested_by_device=(run.first.metadata or {}).get("source_device_id"),
            items=waiting,
        )
        run.opened_at = time.time()
        self._tell(run.group)

    def _close(self, run: _Run, status: ApprovalGroupStatus) -> None:
        group, run.group = run.group, None
        if group is None:
            return
        closed = group.model_copy(update={"status": status})
        self._tell(closed)
        if run.trace_id is not None:
            items = [
                {"task_id": i.task_id, "title": i.title, "capability": i.confirmation.capability, "alone": i.alone}
                for i in group.items
            ]
            attributes = {"group_id": group.id, "outcome": status.value, "items": items}
            get_tracer().record_span(run.trace_id, "approval.group", start=run.opened_at, attributes=attributes)

    def _tell(self, group: ApprovalGroup) -> None:
        self._emit(EventType.APPROVAL_GROUP, group.model_dump(mode="json"))

    async def _rest(self, run: _Run, step: str) -> None:
        """``step`` cannot do anything until somebody else did."""
        run.busy.discard(step)
        await run.turns[step].give_back()
        self.look(run)

    def _run_of(self, task: Task) -> _Run | None:
        run = self._runs.get(str((task.metadata or {}).get(GROUPS_KEY)))
        return run if run is not None and run.user_id == task.user_id else None


def _item(task: Task) -> ApprovalItem | None:
    if task.confirmation is None:
        return None
    return ApprovalItem(
        task_id=task.id,
        title=task.name,
        confirmation=task.confirmation,
        parameters_hash=action_hash(task),
        alone=effect_of(task.capability or "", task.parameters) is CapabilityEffect.HARD_TO_UNDO,
    )


__all__ = [
    "GROUPS_KEY",
    "MAX_GROUPS",
    "TOO_MANY_QUESTIONS",
    "ApprovalGroup",
    "ApprovalGroupStatus",
    "ApprovalGroups",
    "ApprovalItem",
    "GroupNotOpenError",
    "PlanSteps",
    "action_hash",
    "asks_alone",
    "may_share_a_question",
    "still_waits",
]

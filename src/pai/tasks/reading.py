"""One question for everything a script reads (PAI-ORCH-045, section 4.1).

The first reading step that would ask the user carries all places of its script; the other steps wait for that answer.
Answers live here, in memory, and only while the script runs: after a restart, and for the next request, PAI asks again.
This module only remembers and compares. Whether an action is allowed at all was decided before (``TaskManager.gate``),
and a place can only take the place of the user's answer, never of a refusal.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from enum import StrEnum

from pai.planning.models import TaskSpec
from pai.planning.script.places import (
    ReadPlace,
    ReadStep,
    may_be_grouped,
    only_known_values,
    place_of,
    read_steps,
    without_inner,
)
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import Task

#: Metadata of a step whose script has places, set by ``ReadingApprovals.of_script``: the id of the run. The id is random
#: and known only here, so a stored or made-up mark opens nothing.
READING_KEY = "reading_run"
#: Says whether a capability asks the user when the script calls it on a device.
Asks = Callable[[str, str, str], Awaitable[bool]]


class Reading(StrEnum):
    """What the gate does with a step that needs the user's approval."""

    ASK = "ask"
    ALLOWED = "allowed"
    DECLINED = "declined"


@dataclass(slots=True)
class _Question:
    """Open from the moment a step starts to ask until it goes on, whatever the answer is."""

    places: dict[str, tuple[ReadPlace, ...]] = field(default_factory=dict)  # id in the question -> what it stands for
    closed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(slots=True)
class _Run:
    user_id: str
    steps: dict[str, ReadStep]
    places: list[ReadPlace]
    answers: dict[ReadPlace, bool] = field(default_factory=dict)
    question: _Question | None = None
    asked_by: str | None = None


class ReadingApprovals:
    """What the user allowed the running scripts to read."""

    def __init__(self, asks: Asks) -> None:
        """``asks(user_id, capability, device_id)``: only what would ask belongs in the question."""
        self._asks = asks
        self._runs: dict[str, _Run] = {}

    @contextmanager
    def of_script(self, user_id: str, tasks: Iterable[TaskSpec]) -> Iterator[None]:
        """While this is open, one answer covers everything ``tasks`` (one script) read in the same place."""
        every = list(tasks)
        steps = read_steps(every)
        if not steps:
            yield
            return
        run_id = uuid.uuid4().hex
        places = without_inner(place for step in steps.values() for place in step.places)
        self._runs[run_id] = _Run(user_id=user_id, steps=steps, places=places)
        for task in every:
            if task.id in steps:
                task.metadata = {**(task.metadata or {}), READING_KEY: run_id}
        try:
            yield
        finally:
            run = self._runs.pop(run_id)
            if run.question is not None:
                run.question.closed.set()

    async def check(
        self, task: Task, waiting: Callable[[], AbstractAsyncContextManager[None]] = nullcontext
    ) -> tuple[Reading, dict[str, tuple[ReadPlace, ...]]]:
        """Whether an answer already covers ``task``. If it has to ask, also the places to ask about, by id.

        Waits while another step of the same script is asking, inside ``waiting``. A step that gets places back has to call ``close`` when it
        does not wait for the user any more."""
        run, place = self._find(task)
        if run is None or place is None:
            return Reading.ASK, {}
        while True:
            if place in run.answers:
                return (Reading.ALLOWED if run.answers[place] else Reading.DECLINED), {}
            if run.question is None:
                break
            async with waiting():
                await run.question.closed.wait()
        run.question, run.asked_by = _Question(), task.id  # from here on the others wait
        try:
            run.question.places = await self._to_ask(run, place)
        except BaseException:
            self.close(task)
            raise
        if not run.question.places:
            self.close(task)
        return Reading.ASK, run.question.places if run.question is not None else {}

    def answer(self, task: Task, allowed: Iterable[str]) -> bool:
        """Keep the user's answer to the question ``task`` asks: the places with these ids, and none of the others.

        Returns:
            Whether ``task`` itself may read. Without an open question (the server was restarted) it may not.

        Raises:
            ValueError: An id that was not in the question.
        """
        run = self._run_of(task)
        if run is None or run.question is None or run.asked_by != task.id:
            return False
        chosen = set(allowed)
        if unknown := chosen - set(run.question.places):
            raise ValueError(f"not in the question: {sorted(unknown)}")
        for key, places in run.question.places.items():
            run.answers.update(dict.fromkeys(places, key in chosen))
        _, place = self._find(task)
        return place is not None and run.answers.get(place, False)

    def close(self, task: Task) -> None:
        """``task`` does not wait for the user any more; whoever waited for the answer looks again."""
        run = self._run_of(task)
        if run is not None and run.question is not None and run.asked_by == task.id:
            run.question.closed.set()
            run.question = run.asked_by = None

    def _run_of(self, task: Task) -> _Run | None:
        run = self._runs.get(str((task.metadata or {}).get(READING_KEY)))
        return run if run is not None and run.user_id == task.user_id else None

    def _find(self, task: Task) -> tuple[_Run | None, ReadPlace | None]:
        """The run of a step and the place it reads, if the answer about a place may stand for it at all."""
        run, capability = self._run_of(task), task.capability or ""
        tainted = (task.metadata or {}).get(TAINTED_INPUTS_KEY) or ()
        if run is None or not may_be_grouped(capability) or not only_known_values(tainted, capability):
            return None, None
        return run, place_of(task.device_id, capability, task.parameters or {}, run.places)

    async def _to_ask(self, run: _Run, own: ReadPlace) -> dict[str, tuple[ReadPlace, ...]]:
        """The places nobody answered yet whose steps would ask. Nothing when only this one question would come."""
        questions = 0
        wanted = {own}
        for step in run.steps.values():
            around = {_place_around(place, run.places) for place in step.places}
            open_places = [place for place in around if place not in run.answers]
            if not open_places or not await self._asks(run.user_id, step.capability, open_places[0].device_id):
                continue
            questions += 2 if step.in_loop else 1
            wanted.update(open_places)
        if questions <= 1:
            return {}
        alike: dict[tuple[str, str], list[ReadPlace]] = {}  # two tools with the same words are one line
        for place in run.places:
            if place in wanted:
                alike.setdefault((place.device_id, place.text), []).append(place)
        return {str(number): tuple(places) for number, places in enumerate(alike.values(), 1)}


def _place_around(place: ReadPlace, places: Iterable[ReadPlace]) -> ReadPlace:
    """The one of ``places`` that stands for ``place`` in the question: itself, or the folder around it."""
    return next((one for one in places if without_inner([one, place]) == [one]), place)


__all__ = ["READING_KEY", "Reading", "ReadingApprovals"]

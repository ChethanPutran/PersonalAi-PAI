"""The calls the scripts of one request made, and which of them a new script need not make again (PAI-ORCH-044, section 7).

When a script goes on after a failure or after `more(...)`, the model writes the whole script again. A call that is done is not made a second
time: its result is used, each at most once. A call that failed the same way is not made again either.

The scheduler asks right before it starts a call, when every value is known, so this holds for values a script works out
and for the rounds of a loop. Kept in memory for one request; nothing of it is stored.
"""

from __future__ import annotations

import json
import posixpath
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from pai.planning.foreach import CHILD_SEPARATOR
from pai.planning.models import TaskSpec
from pai.planning.recovery import REPLANNABLE, failure_class_of
from pai.planning.script.table import takes_file
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.tasks.failure import classify_failure
from pai.tasks.models import TaskResult


@dataclass(slots=True)
class _Made:
    """One call and how it ended."""

    spec: TaskSpec  # with the values it was made with
    result: TaskResult
    stage: int  # of the request, for the entry in the results
    turn: int  # which script of the request made it, counted from 1
    changes: bool
    used: bool = False  # by the script that runs now

    @property
    def key(self) -> str:
        return _key(self.spec)


@dataclass(frozen=True, slots=True)
class Ended:
    """A call of the script that runs now: made, or taken from an earlier script."""

    spec: TaskSpec  # with the values it was made with
    result: TaskResult


@dataclass
class CallLog:
    """Everything that was called for one request."""

    _made: list[_Made] = field(default_factory=list)
    _stage: int = 1
    _turn: int = 1
    _changed: bool = False  # the script that runs now changed something itself
    _touched: set[str] = field(default_factory=set)  # the files and folders it did that to
    _ended: dict[str, Ended] = field(default_factory=dict)  # every call of the script that runs now, by step and round

    @property
    def goes_on(self) -> bool:
        """Whether the script that runs now follows another one."""
        return bool(self._turn > 1)

    def go_on(self, stage: int) -> None:
        """A new script starts, as this stage of the request. Every result so far is there for it."""
        self._stage, self._changed = stage, False
        self._turn += 1
        self._touched.clear()
        self._ended.clear()
        for call in self._made:
            call.used = False

    def take(self, spec: TaskSpec) -> TaskResult | None:
        """The result of a call that need not be made, ``None`` when it has to be made.

        ``spec`` has the values it would be made with."""
        known = self._known(spec)
        if known is not None:
            self._ended[spec.id] = Ended(spec, known)
        return known

    def _known(self, spec: TaskSpec) -> TaskResult | None:
        before = [call for call in self._made if call.turn < self._turn and call.key == _key(spec)]
        done = next((call for call in before if call.result.success and not call.used), None)
        if done is not None and self._still_true(done):
            done.used = True
            return _again(done.result)
        failed = next((call for call in reversed(before) if not call.result.success), None)
        if failed is not None and not self._may_work_now(failed, changed=self._changed):
            return _again(failed.result)
        return None

    def keep(self, spec: TaskSpec, result: TaskResult) -> None:
        """A call was made and ended."""
        changes = effect_of(spec.capability or "", spec.parameters) is not CapabilityEffect.READS
        self._made.append(_Made(spec, result, self._stage, self._turn, changes))
        self._ended[spec.id] = Ended(spec, result)
        if changes and result.success:
            self._changed = True
            self._touched |= _paths_of(spec)

    def keep_error(self, spec: TaskSpec, error: Exception) -> None:
        """A call was refused or broke: it was not allowed, or the user said no."""
        kind = classify_failure(exc=error).failure_class
        text = f"{type(error).__name__}: {error}"
        self.keep(spec, TaskResult(task_id=spec.id, error=text, failure_class=kind.value))

    def repeated(self, tasks: Iterable[TaskSpec]) -> list[TaskSpec]:
        """The steps of a new script that would only fail again: known before it runs, as far as values are written out.
        Not those in a ``try``: there the script says what to do then."""
        found: list[TaskSpec] = []
        changed = False
        for task in tasks:
            call = task.script
            before = [] if call is None or call.computed else [one for one in self._made if one.key == _key(task)]
            if any(one.result.success for one in before):
                continue
            if any(not self._may_work_now(one, changed=changed) for one in before):
                if call is not None and not call.in_try:
                    found.append(task)
                continue
            changed = changed or effect_of(task.capability or "", task.parameters) is not CapabilityEffect.READS
        return found

    def left_over(self) -> Iterator[dict[str, Any]]:
        """What earlier scripts changed and the last one does not mention, as results of the plan: it happened, so the
        reply has to know."""
        for call in self._made:
            if call.turn < self._turn and call.changes and call.result.success and not call.used:
                entry = call.result.model_dump(mode="json")
                yield {**entry, "spec_id": call.spec.id, "capability": call.spec.capability, "stage": call.stage}

    def ended(self, step: str) -> list[Ended]:
        """The calls of one step: one, or one per round in the order of the rounds."""
        rounds = [name for name in self._ended if name == step or name.startswith(f"{step}{CHILD_SEPARATOR}")]
        return [self._ended[name] for name in sorted(rounds, key=lambda name: (len(name), name))]

    def _still_true(self, done: _Made) -> bool:
        """What was read may be different after the new script changed something. What was changed stays changed, unless
        the new script worked on the same file."""
        if not done.changes:
            return not self._changed
        return not any(_overlap(one, two) for one in _paths_of(done.spec) for two in self._touched)

    @staticmethod
    def _may_work_now(failed: _Made, *, changed: bool) -> bool:
        """``mkdir`` and then the copy that failed without the folder. What was not allowed stays so."""
        return changed and failure_class_of(failed.result.model_dump()) in REPLANNABLE


def _key(spec: TaskSpec) -> str:
    """The same tool on the same device with the same values."""
    values = json.dumps(spec.parameters or {}, sort_keys=True, default=str)
    return f"{spec.capability}|{spec.preferred_device or ''}|{values}"


def _again(result: TaskResult) -> TaskResult:
    """A copy, because the scheduler writes on the result which step it belongs to."""
    return result.model_copy(update={"reused": True})


def _paths_of(spec: TaskSpec) -> set[str]:
    """The files and folders a call works on, with their device in front."""
    values = [value for name, value in (spec.parameters or {}).items() if takes_file(spec.capability or "", name)]
    paths = [path for value in values for path in (value if isinstance(value, list) else [value])]
    return {f"{spec.preferred_device}:{posixpath.normpath(path)}" for path in paths if isinstance(path, str) and path}


def _overlap(one: str, two: str) -> bool:
    return one == two or one.startswith(f"{two.rstrip('/')}/") or two.startswith(f"{one.rstrip('/')}/")


__all__ = ["CallLog", "Ended"]

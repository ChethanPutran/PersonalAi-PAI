"""Large texts of steps, kept apart from their tasks (PAI-ORCH-047 step 3, PAI-ORCH-009).

A task is stored, traced and sent to the app each time it changes. A text of 200 KB would travel all of these ways many
times, so the task carries its beginning and how long it is, and the text waits in the ``ArtifactStore`` (one hour, only
for its owner). It is put back for the one call that needs it. When it is gone by then the step fails: the beginning of a
text is never written as if it were all of it.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from loguru import logger

from pai.planning.large_values import MAX_INLINE_BYTES, may_be_kept
from pai.planning.models import TaskSpec
from pai.tasks.models import Task
from pai.transfer.artifacts import ArtifactError, ArtifactStore

if TYPE_CHECKING:
    from pai.orchestration.execution_context import ExecutionContext

#: Task metadata: parameter -> the id of its text in the store. Only ``put_away`` writes it.
KEPT_VALUES_KEY = "kept_values"
#: What of the text stays with the task, for the question to the user, the app and the trace.
SHOWN_CHARS = 2_000


class KeptValueGone(ValueError):
    """The text of a step is no longer there. Trying the same again does not bring it back."""

    retryable = False


class KeptValues:
    """Puts large texts away before a task is made, and back when it runs."""

    def __init__(self, store: ArtifactStore) -> None:
        """``store``: the server's files for tasks."""
        self._store = store

    def put_away(self, spec: TaskSpec, context: ExecutionContext) -> TaskSpec:
        """``spec`` with the beginning of each large text in its place.

        A text the store does not take (too many files of this user) stays where it is: that costs space, not the step."""
        metadata = {name: value for name, value in (spec.metadata or {}).items() if name != KEPT_VALUES_KEY}
        parameters, kept = dict(spec.parameters or {}), dict[str, str]()
        for name, value in parameters.items():
            if not (isinstance(value, str) and may_be_kept(spec.capability, name)):
                continue
            data = value.encode("utf-8", "replace")
            if len(data) <= MAX_INLINE_BYTES:
                continue
            origin = {"capability": spec.capability, "spec_id": spec.id, "request_id": context.request_id}
            try:
                held = self._store.create(
                    context.user_id, data, name=f"{spec.id}-{name}.txt", origin=origin, working=True
                )
            except (ArtifactError, OSError) as err:
                logger.warning("The text for {!r} of step {} stays with its task: {}", name, spec.id, err)
                continue
            kept[name] = held.id
            parameters[name] = f"{value[:SHOWN_CHARS]}\n… ({len(value):,} characters in all)"
        if not kept:
            return (
                spec if KEPT_VALUES_KEY not in (spec.metadata or {}) else dataclasses.replace(spec, metadata=metadata)
            )
        return dataclasses.replace(spec, parameters=parameters, metadata={**metadata, KEPT_VALUES_KEY: kept})

    def put_back(self, task: Task) -> Task:
        """``task`` as its tool gets it: a copy with the whole texts. Raises ``KeptValueGone``."""
        kept = _kept(task)
        if not kept:
            return task
        whole: dict[str, Any] = dict(task.parameters or {})  # Any: JSON of any capability
        for name, art_id in kept.items():
            try:
                whole[name] = self._store.get(task.user_id or "", art_id).path.read_text(encoding="utf-8")
            except (ArtifactError, OSError) as err:
                raise KeptValueGone(
                    f"value_expired: the text for {name!r} was kept for an hour and is gone. Please ask again."
                ) from err
        return task.model_copy(update={"parameters": whole})

    def forget(self, task: Task) -> None:
        """The step worked: its texts are not needed any more."""
        for art_id in _kept(task).values():
            self._store.remove(task.user_id or "", art_id)


def _kept(task: Task) -> dict[str, str]:
    return (task.metadata or {}).get(KEPT_VALUES_KEY) or {}


__all__ = ["KEPT_VALUES_KEY", "KeptValueGone", "KeptValues"]

"""What a run teaches the repair lessons (PAI-MEM-014): which look made a replaced step work, and how steps went."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pai.common.enums.permission import Origin
from pai.memory.manager import MemoryManager
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.explore import may_look
from pai.planning.models import TaskSpec
from pai.planning.recovery import failure_class_of
from pai.tasks.failure import FailureClass


async def remember_replacements(
    memory: MemoryManager | None,
    context: ExecutionContext,
    *,
    failed_specs: Sequence[TaskSpec],
    failed: Sequence[Mapping[str, Any]],
    replacements: Sequence[TaskSpec],
    results: Sequence[Any],  # TaskResult of the replacement run
    explored: Sequence[Mapping[str, Any]],
) -> None:
    """A replan replaced failed steps. Learn where a step of the same tool then worked after a look."""
    if memory is None or context.origin is not Origin.USER_DIRECT:
        return
    ran = {r.spec_id for r in results if r.success}
    looks = [str(r.get("capability")) for r in explored if r.get("success")]
    looks += [t.capability for t in replacements if t.id in ran and t.capability and may_look(t.capability)]
    classes = {str(f.get("spec_id") or f.get("task_id")): failure_class_of(dict(f)) for f in failed}
    for old in failed_specs:
        new = [t for t in replacements if t.id in ran and t.capability == old.capability]
        if old.capability and old.id in classes and len(new) == 1:
            await memory.remember_repair(
                context.user_id,
                capability=old.capability,
                before=old.parameters,
                after=new[0].parameters,
                failure_class=classes[old.id],
                looked_with=[c for c in looks if c != old.capability],
                session_id=context.session_id,
                goal=context.goal or "",
                device_id=old.preferred_device,
                request_id=context.request_id,
            )


async def observe_run(
    memory: MemoryManager | None,
    user_id: str,
    results: Sequence[Mapping[str, Any]],
    corrected: Sequence[tuple[str, FailureClass]] = (),
    specs: Sequence[TaskSpec] = (),
) -> None:
    """Count how the steps went, for the lessons the planner was given, and age the names that were not found."""
    if memory is None:
        return
    failed = list(corrected)
    worked: list[str] = []
    by_id = {t.id: t for t in specs}
    for result in results:
        capability = str(result.get("capability") or "")
        if result.get("success"):
            if capability not in {c for c, _ in corrected}:
                worked.append(capability)
        elif result.get("error"):
            failure = failure_class_of(dict(result))
            failed.append((capability, failure))
            spec = by_id.get(str(result.get("spec_id")))
            if spec is not None:
                await memory.name_not_found(user_id, capability, spec.parameters, failure)
    await memory.observe_repairs(user_id, failed=failed, worked=worked)


__all__ = ["observe_run", "remember_replacements"]

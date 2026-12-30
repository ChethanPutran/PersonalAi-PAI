"""Before a plan runs: can the devices of its file transfers do their part? (ISS-0495)

A transfer is usually the last step. What it needs from a device (online, remote use allowed, the Files plugin) used to be
found out there, one thing per attempt, after the user had approved every step before it. Here everything missing is
collected first and becomes one question, so nothing has run yet and the answer starts the whole request again.
"""

from __future__ import annotations

import uuid

from loguru import logger

from pai.common.enums.permission import Origin
from pai.common.enums.task import TaskType
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID
from pai.planning.models import Plan, TaskSpec
from pai.transfer.handlers import resolve_transfer_devices
from pai.transfer.service import TransferService

TRANSFER_CAPABILITY = "transfer.send"
# Somebody is there to read a question and fix the device.
_ATTENDED = frozenset({Origin.USER_DIRECT, Origin.VOICE})


def _question(problems: list[str]) -> str:
    listed = "\n".join(f"- {problem}" for problem in problems)
    return (
        f"Before I start: the file can't be sent yet.\n{listed}\n"
        'Nothing has been run. Once that is fixed, reply "done" and I will do the whole request.'
    )


async def _missing(service: TransferService, step: TaskSpec, context: ExecutionContext) -> tuple[str, ...]:
    """What stands in the way of one transfer step, in words. A device that cannot be told is left to the step itself."""
    try:
        source, destination = await resolve_transfer_devices(
            service, context.user_id, step.parameters or {}, context.source_device_id
        )
    except ValueError:
        return ()
    return await service.missing_for(
        context.user_id, from_device=source, to_device=destination, source_device_id=context.source_device_id
    )


async def transfer_question(service: TransferService, plan: Plan, context: ExecutionContext) -> Plan | None:
    """A plan that only asks the user to fix what the transfers of ``plan`` lack; None when it can run as it is.

    Never fails a request: a check that breaks leaves the plan alone, and the transfer checks everything again itself."""
    steps = [t for t in plan.tasks if t.capability == TRANSFER_CAPABILITY]
    if not steps or context.origin not in _ATTENDED:
        return None
    try:
        found = [problem for step in steps for problem in await _missing(service, step, context)]
    except Exception as exc:  # noqa: BLE001 - an early hint only; the transfer itself still refuses
        logger.warning("Transfer check before the plan failed: {}", exc)
        return None
    if not found:
        return None
    problems = list(dict.fromkeys(found))  # two files to one phone: say it once
    logger.info("Plan {} not started: {} thing(s) missing for its file transfer", plan.id, len(problems))
    question = TaskSpec(
        id="task_1",
        name="Ask to prepare the devices",
        type=TaskType.ONE_SHOT,
        capability=CHAT_ASK_CAPABILITY_ID,
        parameters={"question": _question(problems), "options": ["Done", "Cancel"]},
    )
    return Plan(
        id=f"plan_{uuid.uuid4().hex[:12]}",
        goal=plan.goal,
        tasks=[question],
        context=plan.context,
        metadata={"planner": "default", "asked": "transfer_not_ready"},
    )

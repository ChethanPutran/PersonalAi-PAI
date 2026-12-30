"""One approval per folder while looking around (PAI-ORCH-038, 5.9) through the real TaskManager and SecurityManager:
what the flow passes for a covered look answers for an ordinary read, never for a HIGH-risk one or an admin policy."""

import dataclasses

import pytest

from pai.common.enums.permission import Origin
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.explore import EXPLORE_STAGE, EXPLORE_TAINT_PARAM, folder_question
from pai.planning.models import TaskSpec
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import TaskStatus

pytestmark = pytest.mark.asyncio


async def look(kit, capability, id_, *, covered):
    ctx = ExecutionContext(
        user_id=kit.user,
        session_id="s1",
        request_id="r1",
        origin=Origin.USER_DIRECT,
        stage=EXPLORE_STAGE,
        metadata={"allowed_devices": [kit.device]},
    )
    spec = TaskSpec(id=id_, capability=capability, parameters={"n": id_}, preferred_device=kit.device, timeout=5)
    if covered:
        ctx = dataclasses.replace(ctx, pre_approved=True, admin_pre_approval=True)
    else:
        spec.metadata = {TAINTED_INPUTS_KEY: [EXPLORE_TAINT_PARAM]}
        spec.confirmation_reason = folder_question("/data/app", "Desktop")
    await kit.tm.run(spec, ctx, wait=False)
    task = await kit.tm.find_by_idempotency_key(ctx.task_key(id_), user_id=kit.user, session_id="s1")
    return await kit.settle(task.id)


async def test_the_first_look_asks_for_the_folder_once_only_even_with_a_remembered_approval(kit):
    remembered = await kit.run("act.low")
    await kit.confirm(remembered, "always", mode="any")
    task = await look(kit, "act.low", "look_1", covered=False)
    assert task.status == TaskStatus.PAUSED and [s.value for s in task.confirmation.allowed_scopes] == ["once"]
    assert "/data/app" in task.confirmation.reason and "until this request ends" in task.confirmation.reason
    _, done = await kit.confirm(task, "once")
    assert done.status == TaskStatus.COMPLETED and done.requires_confirmation  # how the flow knows it was approved


async def test_a_covered_look_does_not_ask_again(kit):
    task = await look(kit, "act.low", "look_2", covered=True)
    assert task.status == TaskStatus.COMPLETED and not task.confirmation


async def test_a_covered_look_never_answers_for_a_high_risk_action(kit):
    task = await look(kit, "act.high", "look_3", covered=True)
    assert task.status == TaskStatus.PAUSED

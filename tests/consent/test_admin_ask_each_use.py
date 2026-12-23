"""End to end through the real TaskManager and SecurityManager: an admin's "Ask before each use" plugin policy
(pai.plugins.policies, PAI-PLG-017) makes every action of the plugin ask, for that run only, whatever would have
answered for it (no approval needed, a remembered "always", a server pre-approval). Off again = as before."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.orchestration.execution_context import ContextManager
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.plugins.policies import ASK_EACH_USE_REASON
from pai.security.consent.models import ConsentError
from pai.tasks.models import TaskStatus

pytestmark = pytest.mark.asyncio


class Policies:
    """The service's one question, switchable per test."""

    def __init__(self) -> None:
        self.asks = False

    async def asks_each_use(self, plugin_id, capability):
        return self.asks and plugin_id == "p1"


@pytest.fixture
def policy_kit(kit):
    policies = Policies()
    kit.tm.plugin_policies = policies
    kit.sec.plugin_policies = policies
    kit.policies = policies
    return kit


async def test_an_action_that_never_asks_asks_once_only_with_the_reason(policy_kit):
    policy_kit.policies.asks = True
    t = await policy_kit.run("act.free")
    assert t.status == TaskStatus.PAUSED and t.confirmation is not None
    assert [s.value for s in t.confirmation.allowed_scopes] == ["once"] and t.confirmation.admin_asks_each_use
    assert t.confirmation_reason == ASK_EACH_USE_REASON
    with pytest.raises(ConsentError):  # nothing broader than this run can be approved
        await policy_kit.confirm(t, "always")
    _, done = await policy_kit.confirm(t, "once")
    assert done.status == TaskStatus.COMPLETED


async def test_a_remembered_always_and_a_pre_approval_do_not_answer(policy_kit):
    t = await policy_kit.run("act.low")
    await policy_kit.confirm(t, "always", mode="any")
    assert (await policy_kit.run("act.low")).status == TaskStatus.COMPLETED  # remembered
    policy_kit.policies.asks = True
    assert (await policy_kit.run("act.low")).status == TaskStatus.PAUSED
    assert (await policy_kit.run("act.low", pre_approved=True)).status == TaskStatus.PAUSED
    policy_kit.policies.asks = False  # turned off: the remembered approval answers again
    assert (await policy_kit.run("act.low")).status == TaskStatus.COMPLETED
    assert (await policy_kit.run("act.free")).status == TaskStatus.COMPLETED


class ByName:
    """A single action is resolved from a dict; the kit's resolver reads a step object."""

    def __init__(self, resolver) -> None:
        self.resolver = resolver

    async def resolve(self, task, user_id):
        return await self.resolver.resolve(SimpleNamespace(**task), user_id)


async def test_an_agents_action_asks_too(policy_kit):
    """ISS-0410: a single action (an agent's tool call) goes through the same gate as a planned step."""
    orch = TaskOrchestrator.__new__(TaskOrchestrator)
    orch.context_manager = ContextManager()
    orch.task_manager = policy_kit.tm
    orch.capability_resolver = ByName(policy_kit.tm.capability_resolver)
    orch.device_selector = policy_kit.tm.device_selector
    orch.security_manager = policy_kit.sec
    policy_kit.policies.asks = True

    call = asyncio.create_task(
        orch.execute_action(user_id=policy_kit.user, capability="act.free", device_id=policy_kit.device, session_id="s1")
    )
    try:
        for _ in range(100):
            tasks = await policy_kit.tm.list()
            if tasks and tasks[0].status == TaskStatus.PAUSED:
                break
            await asyncio.sleep(0.02)
        assert [t.status for t in tasks] == [TaskStatus.PAUSED] and not policy_kit.invokes
        assert tasks[0].confirmation_reason == ASK_EACH_USE_REASON
        assert [s.value for s in tasks[0].confirmation.allowed_scopes] == ["once"]
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)

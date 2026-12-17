"""End to end through the real TaskManager and SecurityManager: an admin's "Ask before each use" plugin policy
(pai.plugins.policies, PAI-PLG-017) makes every action of the plugin ask, for that run only, whatever would have
answered for it (no approval needed, a remembered "always", a server pre-approval). Off again = as before."""

import pytest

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

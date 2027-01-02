"""A built-in capability can opt in to the approval dialog (transfer.send does): it pauses behind the same
confirmation gate as a plugin action, shows the risk, and can only be remembered for the exact file + destination."""

import pytest
from consent_kit import DEVICE

from pai.orchestration.capability_router import CapabilityTarget
from pai.security.consent.models import ConsentError
from pai.tasks.models import TaskStatus

pytestmark = pytest.mark.asyncio

PARAMS = {"path": "/home/me/model.bin", "to_device": "phone"}


class BuiltinSelector:
    """Routes like a built-in: no device plugin involved (requires_device=False)."""

    def is_initialized(self):
        return True

    async def select(self, **kw):
        return CapabilityTarget(
            capability=kw["capability"],
            plugin_id="builtin",
            device_id=DEVICE,
            executor_id="device_executor",
            device_type="server",
            requires_device=False,
        )


@pytest.fixture
def builtin_kit(kit):
    kit.tm.device_selector = BuiltinSelector()
    kit.tm.confirming_builtins["transfer.send"] = "Copy a file from one of your devices to another"
    return kit


async def test_an_opted_in_builtin_waits_for_the_user_and_shows_what_it_will_do(builtin_kit):
    t = await builtin_kit.run("transfer.send", PARAMS)
    assert t.status == TaskStatus.PAUSED and t.confirmation is not None
    c = t.confirmation
    assert c.risk == "high" and [s.value for s in c.allowed_scopes] == ["once", "session"]
    assert c.required_binding_keys == ["path", "to_device"]
    assert {p.name for p in c.parameters_summary} == {"path", "to_device"}
    assert "another" in t.confirmation_reason


async def test_a_builtin_that_did_not_opt_in_runs_without_asking(builtin_kit):
    builtin_kit.tm.confirming_builtins.clear()
    t = await builtin_kit.run("transfer.send", PARAMS)
    assert t.status != TaskStatus.PAUSED


async def test_a_server_pre_approval_skips_the_prompt(builtin_kit):
    t = await builtin_kit.run("transfer.send", PARAMS, pre_approved=True)
    assert t.status != TaskStatus.PAUSED


async def test_remembering_it_for_any_file_is_refused_but_the_exact_file_and_destination_is_fine(builtin_kit):
    t = await builtin_kit.run("transfer.send", PARAMS)
    with pytest.raises(ConsentError) as e:
        await builtin_kit.confirm(t, "session", mode="any")
    assert e.value.code == "binding_too_broad"
    grant, done = await builtin_kit.confirm(t, "session", mode="keys", keys=["path", "to_device"])
    assert grant is not None and done.status != TaskStatus.PAUSED

    again = await builtin_kit.run("transfer.send", {**PARAMS, "dest_path": "~/Desktop"})  # same file + device
    assert again.status != TaskStatus.PAUSED
    other_file = await builtin_kit.run("transfer.send", {**PARAMS, "path": "/home/me/.bashrc"})
    assert other_file.status == TaskStatus.PAUSED  # a different file asks again
    other_dev = await builtin_kit.run("transfer.send", {**PARAMS, "to_device": "laptop"})
    assert other_dev.status == TaskStatus.PAUSED


async def test_an_accepted_offer_asks_even_with_a_grant_or_a_pre_approval(builtin_kit):
    """PAI-AGT-008 A3: the words of an offer hold names others wrote."""
    first = await builtin_kit.run("transfer.send", PARAMS)
    await builtin_kit.confirm(first, "session", mode="keys", keys=["path", "to_device"])
    assert (await builtin_kit.run("transfer.send", PARAMS)).status != TaskStatus.PAUSED
    offered = await builtin_kit.run("transfer.send", PARAMS, from_suggestion=True)
    assert offered.status == TaskStatus.PAUSED
    assert (await builtin_kit.run("transfer.send", PARAMS, pre_approved=True, from_suggestion=True)).status == (
        TaskStatus.PAUSED
    )

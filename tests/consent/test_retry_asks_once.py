"""A failed step never shows the user the same approval a second time (ISS-0492)."""

import pytest

from pai.tasks.approval_use import APPROVAL_USED_UP_NOTE
from pai.tasks.models import TaskRetryPolicy, TaskStatus

TEMPORARY = "connection reset by peer"


@pytest.fixture
def flaky(kit):
    """The kit with quick retries and a device whose first answer is a temporary failure."""
    kit.tm.retry_policy = TaskRetryPolicy(default_max_retries=2, base_delay_seconds=0, max_delay_seconds=0, jitter=0.0)
    kit.failures = [TEMPORARY]
    return kit


async def test_a_step_approved_once_fails_instead_of_asking_again(flaky):
    task = await flaky.run("act.low")
    assert task.status == TaskStatus.PAUSED
    _, after = await flaky.confirm(task, scope="once")
    assert after.status == TaskStatus.FAILED and len(flaky.invokes) == 1  # one approval, one call
    assert after.error == f"{TEMPORARY} {APPROVAL_USED_UP_NOTE}"


async def test_a_session_approval_covers_the_retry(flaky):
    task = await flaky.run("act.low")
    _, after = await flaky.confirm(task, scope="session")
    assert after.status == TaskStatus.COMPLETED and len(flaky.invokes) == 2


async def test_a_step_that_never_asks_is_retried(flaky):
    after = await flaky.run("act.free")
    assert after.status == TaskStatus.COMPLETED and len(flaky.invokes) == 2


async def test_a_preapproved_step_is_retried(flaky):
    after = await flaky.run("act.low", pre_approved=True)
    assert after.status == TaskStatus.COMPLETED and len(flaky.invokes) == 2


async def test_an_error_nobody_knows_is_reported_at_once(flaky):
    flaky.failures = ["something odd happened"]
    after = await flaky.run("act.free")
    assert after.status == TaskStatus.FAILED and len(flaky.invokes) == 1 and after.retry_count == 0

"""A failure that can never succeed (unknown capability) fails at once — no backoff-and-retry."""

import pytest

from pai.tasks.failure import FailureClass
from pai.tasks.models import Task, TaskResult, TaskStatus, TaskType


def stale_task(**kw) -> Task:
    """What startup recovery finds: a persisted task whose capability no longer exists."""
    return Task(
        name="long",
        type=TaskType.LONG_RUNNING,
        capability="test.sleep",
        user_id="u",
        session_id="s",
        device_id="self",
        executor_id="builtin_executor",
        max_retries=3,
        status=TaskStatus.INITIALIZED,
        **kw,
    )


async def test_unknown_builtin_capability_is_not_retried(task_manager):
    t = stale_task()
    await task_manager.store.create(t)
    result = await task_manager.submit(t.id, wait=True)

    after = await task_manager.get(t.id)
    assert after.status == TaskStatus.FAILED
    assert after.retry_count == 0  # no retries were attempted (max was 3)
    assert "No built-in capability 'test.sleep'" in (after.error or "")
    assert result.retryable is False


def test_retryable_defaults_to_true_and_travels_with_the_result():
    assert TaskResult(task_id="x").retryable is True
    assert TaskResult(task_id="x", retryable=False).retryable is False


@pytest.mark.parametrize(
    "code",
    [
        "file_not_found",
        "not_a_file",
        "path_outside_allowed_roots",
        "already_exists",
        "bad_parameter",
        "permission_denied",
        "bad_command",
        "command_not_found",
        "command_not_whitelisted",
        "cwd_outside_allowed_roots",
        "option_not_allowed",
        "unsafe_repository_config",
    ],
)
def test_an_error_that_the_same_call_will_repeat_is_not_retried(code):
    from pai.executors.device import device_result_retryable

    assert device_result_retryable({"ok": False, "error": code}) is False


def test_the_plugins_own_flag_wins_and_an_unknown_error_stays_retryable():
    from pai.executors.device import device_result_retryable

    assert device_result_retryable({"ok": False, "error": "file_not_found", "retryable": True}) is True
    assert device_result_retryable({"ok": False, "error": "x", "retryable": False}) is False
    assert device_result_retryable({"ok": False, "error": "list_failed"}) is None  # no verdict: its class decides
    assert device_result_retryable({"ok": False}) is None


def test_a_failure_inside_the_pai_device_envelope_is_a_failure():
    from pai.executors.device import plugin_failure

    inner = {"ok": False, "error": "file_not_found", "message": "'/data/pai' does not exist."}
    assert plugin_failure({"ok": True, "data": inner}) == inner  # pai-device wraps plugin results
    assert plugin_failure(inner) == inner  # native apps answer at the top
    assert plugin_failure({"ok": True, "data": {"ok": True, "entries": []}}) is None
    assert plugin_failure({"ok": True, "data": {"entries": []}}) is None
    assert plugin_failure({"ok": True}) is None and plugin_failure("x") is None and plugin_failure(None) is None


async def test_the_result_says_what_kind_of_failure_it_was(task_manager):
    """The scheduler judges a round of a loop by its result alone. The text of a plugin does not tell the class."""
    answer = {"ok": False, "error": "file_too_large", "message": "The file is 17282477 bytes; the limit is 1048576."}
    t = stale_task()
    t.status = TaskStatus.RUNNING
    await task_manager.store.create(t)
    result = await task_manager._handle_failure(
        t, answer["message"], retryable=False, result=TaskResult(task_id=t.id, output=answer)
    )
    assert result.failure_class == FailureClass.INVALID_INPUT
    assert (await task_manager.get(t.id)).failure_class == result.failure_class

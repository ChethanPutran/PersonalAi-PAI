"""Failure classification: the class, the action and whether the same call may be retried."""

import pytest

from pai.tasks.failure import FailureClass as C
from pai.tasks.failure import RecoveryAction as A
from pai.tasks.failure import classify_failure, plugin_error_code, plugin_says_retryable
from pai.tasks.models import TaskResult, TaskRetryPolicy


@pytest.mark.parametrize(
    "error,exc,timed_out,cls,action,retryable",
    [
        ("Task timed out after 10 seconds", None, True, C.TIMEOUT, A.RETRY, True),
        ("whatever", TimeoutError(), False, C.TIMEOUT, A.RETRY, True),
        ("Device d1 did not respond in 5s", None, False, C.TIMEOUT, A.RETRY, True),
        ("HTTP 429 Too Many Requests", None, False, C.RATE_LIMIT, A.RETRY, True),
        ("provider rate limit reached", None, False, C.RATE_LIMIT, A.RETRY, True),
        ("503 Service Unavailable", None, False, C.EXTERNAL_SERVICE, A.RETRY, True),
        ("connection reset by peer", None, False, C.NETWORK, A.RETRY, True),
        ("", ConnectionResetError("reset"), False, C.NETWORK, A.RETRY, True),
        ("Device d1 disconnected before it answered", None, False, C.DEVICE_LOST, A.RESELECT_DEVICE, True),
        ("Executor is busy: x", None, False, C.EXECUTOR_UNAVAILABLE, A.RETRY, True),
        ("llm_reason requires 'prompt' or 'goal'", None, False, C.INVALID_INPUT, A.REPAIR_INPUT, False),
        ("", ValueError("bad"), False, C.INVALID_INPUT, A.REPAIR_INPUT, False),
        ("", KeyError("x"), False, C.INVALID_INPUT, A.REPAIR_INPUT, False),
        ("", FileNotFoundError("nope"), False, C.MISSING_DEPENDENCY, A.REPLAN, False),
        ("No module named 'pypdf'", None, False, C.MISSING_DEPENDENCY, A.REPLAN, False),
        ("", PermissionError("no"), False, C.PERMISSION, A.ASK_USER, False),
        ("Authorization denied: policy", None, False, C.PERMISSION, A.ASK_USER, False),
        ("No space left on device", None, False, C.RESOURCE_EXHAUSTED, A.RESELECT_DEVICE, False),
        ("", MemoryError(), False, C.RESOURCE_EXHAUSTED, A.RESELECT_DEVICE, False),
        ("Verification failed: file is empty", None, False, C.VERIFICATION_FAILED, A.REPLAN, False),
        ("busy", None, False, C.EXECUTOR_UNAVAILABLE, A.RETRY, True),
        ("something odd happened", None, False, C.UNKNOWN, A.ABANDON, False),  # not known to pass by itself (ISS-0492)
        ("", None, False, C.UNKNOWN, A.ABANDON, False),
    ],
)
def test_classification(error, exc, timed_out, cls, action, retryable):
    a = classify_failure(error, exc=exc, timed_out=timed_out)
    assert (a.failure_class, a.action, a.retryable) == (cls, action, retryable), a


def test_an_executor_saying_not_retryable_always_wins_over_a_guess():
    a = classify_failure("503 Service Unavailable", executor_retryable=False)
    assert a.failure_class is C.EXTERNAL_SERVICE and a.retryable is False
    assert classify_failure("odd", executor_retryable=False).retryable is False
    assert classify_failure("503 Service Unavailable", executor_retryable=True).retryable is True


def test_a_plugin_that_says_its_error_will_pass_is_believed():
    said = TaskResult(task_id="t", success=False, output={"ok": False, "error": "warming_up", "retryable": True})
    assert plugin_says_retryable(said) and not plugin_says_retryable(TaskResult(task_id="t", success=False))
    a = classify_failure("warming_up", executor_retryable=True)
    assert (a.failure_class, a.action, a.retryable) == (C.UNKNOWN, A.RETRY, True)
    assert classify_failure("Authorization denied", executor_retryable=True).retryable is False


def test_permission_is_never_retried_and_asks_the_user_even_when_the_text_looks_transient():
    a = classify_failure("Authorization denied: connection policy", exc=PermissionError("x"))
    assert a.failure_class is C.PERMISSION and a.action is A.ASK_USER and not a.retryable


def test_a_timeout_or_lost_device_says_the_action_may_have_run():
    assert classify_failure("", timed_out=True).may_have_run
    assert classify_failure("device d disconnected").may_have_run
    assert not classify_failure("429").may_have_run


def test_rate_limits_wait_longer_and_jitter_spreads_the_wait():
    p = TaskRetryPolicy(base_delay_seconds=1.0, max_delay_seconds=60, jitter=0.0)
    rl = classify_failure("429")
    assert p.delay_for(1, rl.backoff_factor) == 4.0 and p.delay_for(1) == 1.0
    assert p.delay_for(10) == 60.0  # capped as before
    j = TaskRetryPolicy(base_delay_seconds=10.0, jitter=0.2)
    seen = {round(j.delay_for(1), 3) for _ in range(40)}
    assert len(seen) > 5 and all(8.0 <= d <= 12.0 for d in seen)
    assert TaskRetryPolicy(base_delay_seconds=0, jitter=0.5).delay_for(3) == 0


def test_jitter_never_pushes_a_wait_past_the_cap():
    p = TaskRetryPolicy(base_delay_seconds=10.0, max_delay_seconds=10.0, jitter=0.5)
    assert all(p.delay_for(5) <= 10.0 for _ in range(200))
    assert all(p.delay_for(1, factor=4.0) <= 40.0 for _ in range(200))


def test_our_verification_prefix_wins_over_any_words_in_the_manifests_message():
    a = classify_failure("Verification failed: the request timed out and was rate limited (429)")
    assert a.failure_class is C.VERIFICATION_FAILED and not a.retryable and a.action is A.REPLAN
    assert (
        classify_failure("the request timed out: verification failed later").failure_class is C.TIMEOUT
    )  # not our prefix


@pytest.mark.parametrize(
    "code,cls",
    [
        ("file_not_found", C.MISSING_DEPENDENCY),
        ("not_a_file", C.INVALID_INPUT),
        ("bad_parameter", C.INVALID_INPUT),
        ("path_outside_allowed_roots", C.PERMISSION),
        ("path_denied", C.PERMISSION),
        ("command_not_whitelisted", C.PERMISSION),
    ],
)
def test_a_plugins_error_code_decides_whatever_its_message_says(code, cls):
    """ISS-0487: these were all UNKNOWN, so a wrong path was never planned again."""
    assert classify_failure("Some words about it.", code=code).failure_class is cls
    assert classify_failure(code).failure_class is cls


def test_reading_a_folder_as_a_file_is_a_wrong_input():
    assert classify_failure("stat_failed: Is a directory").failure_class is C.INVALID_INPUT


def test_the_code_is_read_from_a_failed_answer_only():
    assert plugin_error_code(TaskResult(task_id="t", output={"ok": False, "error": "not_a_file"})) == "not_a_file"
    assert plugin_error_code(TaskResult(task_id="t", output={"ok": True, "error": "not_a_file"})) is None
    assert plugin_error_code(None) is None

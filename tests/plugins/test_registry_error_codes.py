"""Every error code a registry plugin can answer with has a decided failure class (PAI-ORCH-039 phase 0, ISS-0518).

A code the backend does not know ends as ``unknown``: nothing is tried to recover from it. A new code therefore has to be
put in ``pai.tasks.failure`` or in one of the lists below, which say why it is left out.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from packaging.version import Version

from pai.executors.device import plugin_failure
from pai.planning.recovery import REPLANNABLE
from pai.tasks.failure import FailureClass, RecoveryAction, classify_failure, plugin_error_code
from pai.tasks.models import TaskResult

PLUGINS = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"
SOURCES = {".py", ".kt", ".cpp", ".h", ".html"}
#: How the plugins write a failure: ``_fail("code", ...)``, ``Failure("code", ...)``, ``FilesError("code", ...)``, ``"error": "code"``.
CODE_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r'_?fail\(\s*"([a-z][a-z_]+)"\s*,',
        r'Failure\(\s*"([a-z][a-z_]+)"\s*,',
        r'(?:Error|Exception|error|Err|err)\(\s*(?:code\s*=\s*)?"([a-z]+(?:_[a-z]+)+)"\s*,',
        r'"error"\s*(?:to|:|,|\]\s*=)\s*"([a-z]+(?:_[a-z]+)*)"',
    )
)
#: Only the user can choose: overwrite, another lens, which of two windows. A repair would choose for them.
USERS_CHOICE = frozenset(
    "already_exists ambiguous destination_exists lens_unavailable not_empty process_not_found too_many_open_apps".split()
)
#: The device cannot do it, or not now: no other value helps.
DEVICE_CANNOT = frozenset(
    (
        "camera_error camera_in_use camera_unavailable no_audio_control_tool no_context_attached no_flashlight no_location "
        "no_window no_notification_daemon_detected no_player not_supported nothing_open notify_send_not_installed "
        "playerctl_not_installed systemctl_not_available"
    ).split()
)
#: Says only that it failed: the message decides ("copy_failed: Permission denied" is a refusal), so no code entry.
TEXT_DECIDES = frozenset(
    (
        "action_failed archive_failed budget_exhausted clipboard_read_failed clipboard_write_failed command_failed "
        "copy_failed delete_failed device_error did_not_close docker_failed exec_failed extract_failed failed "
        "gallery_failed gesture_failed git_failed list_failed mkdir_failed "
        "move_failed move_partial notifications_read_failed notify_failed signal_failed spawn_failed stat_failed "
        "store_write_failed system_error tempfile_create_failed tempfile_write_failed tts_failed volume_control_failed "
        "write_failed"
    ).split()
)
#: The class ``timeout`` is sent again, but a command that a plugin stopped waiting for may have taken effect.
NOT_SENT_AGAIN = frozenset({"timeout"})
LEFT_OUT = USERS_CHOICE | DEVICE_CANNOT | TEXT_DECIDES | NOT_SENT_AGAIN


def _latest_sources() -> Iterator[Path]:
    for plugin in sorted(p for p in PLUGINS.iterdir() if p.is_dir()):
        versions = [v for v in plugin.iterdir() if re.fullmatch(r"\d+\.\d+\.\d+", v.name)]
        latest = max(versions, key=lambda v: Version(v.name))
        yield from (
            f
            for f in latest.rglob("*")
            if f.suffix in SOURCES and not {"test", "tests"} & set(f.relative_to(latest).parts)
        )


@pytest.fixture(scope="module")
def codes() -> set[str]:
    found: set[str] = set()
    for source in _latest_sources():
        text = source.read_text(errors="replace")
        for pattern in CODE_PATTERNS:
            found.update(pattern.findall(text))
    return found


def test_every_code_is_decided(codes: set[str]) -> None:
    assert len(codes) > 90, "the search no longer finds the plugins' codes"
    undecided = {
        c
        for c in codes - LEFT_OUT
        if classify_failure("It did not work.", code=c).failure_class is FailureClass.UNKNOWN
    }
    assert not undecided, f"give these a class in pai.tasks.failure, or say here why not: {sorted(undecided)}"


def test_a_code_left_out_really_has_no_class_and_is_still_used(codes: set[str]) -> None:
    assert not [
        c for c in LEFT_OUT if classify_failure("It did not work.", code=c).failure_class is not FailureClass.UNKNOWN
    ]
    assert not LEFT_OUT - codes


@pytest.mark.parametrize(
    "code",
    ["container_not_found", "service_not_found", "app_not_found", "not_found", "bad_command", "not_a_repository"],
)
def test_a_wrong_value_may_be_planned_again_but_is_not_sent_again(code: str) -> None:
    analysis = classify_failure("Some words about it.", code=code)
    assert analysis.failure_class in REPLANNABLE and not analysis.retryable


@pytest.mark.parametrize(
    "code",
    [
        "path_not_allowed",
        "read_only",
        "refused",
        "url_not_allowed",
        "unsafe_archive",
        "unsafe_repository",
    ],
)
def test_a_refusal_is_never_worked_around(code: str) -> None:
    analysis = classify_failure("No such file, invalid parameter.", code=code)
    assert analysis.failure_class is FailureClass.PERMISSION and analysis.action is RecoveryAction.ASK_USER


def test_a_switched_off_setting_is_not_a_refusal_but_is_not_worked_around() -> None:
    analysis = classify_failure("Location is turned off on this phone.", code="location_off")
    assert analysis.failure_class is FailureClass.DEVICE_SETTING and analysis.action is RecoveryAction.ASK_USER
    assert not analysis.retryable and analysis.failure_class not in REPLANNABLE


@pytest.mark.parametrize("code", sorted(USERS_CHOICE))
def test_a_choice_of_the_user_is_not_repaired(code: str) -> None:
    assert classify_failure("It is there already.", code=code).failure_class not in REPLANNABLE


def test_a_general_failure_is_read_from_its_text() -> None:
    assert (
        classify_failure("Could not copy: Permission denied", code="copy_failed").failure_class
        is FailureClass.PERMISSION
    )


def test_a_wrong_timeout_value_is_not_a_timeout() -> None:
    analysis = classify_failure("timeout_ms must be 0 or more", code="invalid_timeout_ms")
    assert analysis.failure_class is FailureClass.INVALID_INPUT and not analysis.retryable and not analysis.may_have_run


def test_the_code_survives_the_way_from_the_device() -> None:
    """pai-device wraps the plugin's answer; the class has to come from the plugin's own code inside it."""
    answer = plugin_failure(
        {"ok": True, "data": {"ok": False, "error": "container_not_found", "message": "Not there."}}
    )
    result = TaskResult(task_id="t", output=answer)
    assert (
        classify_failure("Not there.", code=plugin_error_code(result)).failure_class is FailureClass.MISSING_DEPENDENCY
    )

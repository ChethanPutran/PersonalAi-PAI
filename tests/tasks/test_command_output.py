"""A command whose failure a pipe hid is a failed step, and one that only printed nothing is not (ISS-0511)."""

import subprocess

import pytest

from pai.executors.device import plugin_failure
from pai.planning.recovery import command_failed
from pai.tasks.command_output import COMMAND_FAILED_CODE, hidden_command_failure, without_start_failures


def printed(stderr: str, stdout: str = "", *, exit_code: int = 0, ok: bool = True) -> dict[str, object]:
    return {"ok": ok, "exit_code": exit_code, "stdout": stdout, "stderr": stderr}


@pytest.mark.parametrize(
    "stderr",
    [
        "/bin/sh: 1: /home/u/flutter: Permission denied",  # a folder run as a program, dash
        "bash: line 1: /home/u/flutter: Is a directory",
        "sh: 1: fluter: not found",
        "cat: /home/u/version: No such file or directory\n",
    ],
)
@pytest.mark.parametrize("wrapped", [False, True])  # pai-device puts the plugin's answer one level down
def test_a_pipe_does_not_hide_that_the_command_failed(stderr, wrapped):
    answer = printed(stderr, "\n")
    failure = plugin_failure({"ok": True, "data": answer} if wrapped else answer)
    assert failure is not None and failure["error"] == COMMAND_FAILED_CODE and failure["stderr"] == stderr
    assert command_failed({"capability": "shell.exec", "output": failure})  # so it is looked into


@pytest.mark.parametrize(
    "answer",
    [
        printed(""),  # nothing to say is a normal answer (mkdir, grep through a pipe)
        printed("warning: using the default configuration"),
        printed("cat: /a: No such file or directory", "text of /b"),  # it did produce something
        printed("find: '/root': Permission denied"),  # find goes on past folders it may not read
        {"ok": True, "data": "text"},
        {"ok": True},
    ],
)
def test_a_command_that_worked_stays_a_success(answer):
    assert hidden_command_failure(answer) is None and plugin_failure(answer) is None


def test_a_refusal_by_a_program_is_still_a_refusal():
    refused = "cat: /etc/shadow: Permission denied"
    assert without_start_failures(f"/bin/sh: 1: /opt: Permission denied\n{refused}") == refused
    mixed = printed(f"/bin/sh: 1: /opt: Permission denied\n{refused}", exit_code=1, ok=False)
    assert not command_failed({"capability": "shell.exec", "output": {**mixed, "error": COMMAND_FAILED_CODE}})


def test_what_the_real_shell_prints_is_recognised(tmp_path):
    ran = subprocess.run(
        ["/bin/sh", "-c", f"{tmp_path} --version | awk '{{print $2}}'"], capture_output=True, text=True, check=False
    )
    assert ran.returncode == 0  # the whole problem
    assert hidden_command_failure(printed(ran.stderr, ran.stdout)) is not None

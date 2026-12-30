"""What a shell command's printed errors say about it, when its exit code does not.

A pipe reports the exit code of its LAST program: ``/wrong/path --version | awk '{print $2}'`` ends with 0 and prints
nothing. PAI counted that as done, so the steps after it ran on a version nobody had read (ISS-0511).

Pure functions, no I/O. They only look at what was printed; nothing here runs or changes a command.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

COMMAND_FAILED_CODE = "command_failed"  # the Shell plugins' code: the command ran and ended with an error
HIDDEN_FAILURE_MESSAGE = "The command printed only an error; a later part of the command hid that it failed"

#: The shell could not start a program. It says "Permission denied" for a FOLDER too, so this is a wrong path at least as
#: often as a refusal. ("sh: 1: /opt/tool: Permission denied", "bash: line 1: tool: command not found")
_SHELL_COULD_NOT_START = re.compile(
    r"^(?:/\S*/)?(?:ba|da)?sh: (?:line )?\d+: .+: "
    r"(?:permission denied|is a directory|(?:command )?not found|no such file or directory)\s*$",
    re.I,
)
#: A program's own words for a wrong path. "Permission denied" is left out: ``find`` prints it for folders it skips.
_WRONG_PATH = re.compile(r"no such file or directory|is a directory|not a directory|command not found", re.I)


def _lines(text: object) -> list[str]:
    return [line for line in str(text or "").splitlines() if line.strip()]


def without_start_failures(printed: str) -> str:
    """``printed`` without the lines in which the shell says that it could not start a program."""
    return "\n".join(line for line in _lines(printed) if not _SHELL_COULD_NOT_START.match(line.strip()))


def hidden_command_failure(result: Mapping[str, Any]) -> dict[str, Any] | None:
    """The failure in a command result that claims success, in the shape the Shell plugins use, or None.

    Only when the exit code is 0, NOTHING came out and an error of the kinds above was printed: a command that produced
    something is taken at its word."""
    if result.get("ok") is not True or result.get("exit_code") != 0 or _lines(result.get("stdout")):
        return None
    if not any(
        _SHELL_COULD_NOT_START.match(line.strip()) or _WRONG_PATH.search(line) for line in _lines(result.get("stderr"))
    ):
        return None
    return {**result, "ok": False, "error": COMMAND_FAILED_CODE, "message": HIDDEN_FAILURE_MESSAGE}

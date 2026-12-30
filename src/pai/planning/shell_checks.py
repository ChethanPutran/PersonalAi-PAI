"""Plan check for shell steps: a working folder the user never named (ISS-0483)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SHELL_CAPABILITY = "shell.exec"
WORKING_FOLDER_PARAMETER = "cwd"


def invented_folder_problem(capability: str, params: Mapping[str, Any], goal: str | None) -> str | None:
    """Why the step's working folder cannot be right, for a re-plan; None when there is nothing to say.

    A model asked to "run df -h" once wrote ``cwd: "root"``: no such folder, so the device refused the command after
    the user had approved it. Only a bare name the goal does not contain is reported: a full path (or ``~``) may come
    from the conversation, and whether it is allowed is the device's own rule."""
    folder = params.get(WORKING_FOLDER_PARAMETER)
    if capability != SHELL_CAPABILITY or not isinstance(folder, str) or not folder.strip():
        return None
    name = folder.strip()
    if goal is None or name.startswith(("/", "~")) or name.casefold() in goal.casefold():
        return None
    return (
        f"{WORKING_FOLDER_PARAMETER} is {name!r}, a folder the user did not name. Leave {WORKING_FOLDER_PARAMETER} out "
        "(the command then starts in the default folder) and write any path as a full path in the command itself."
    )

"""Which action that asks every time may take a value from a result (PAI-ORCH-045, section 4.5).

A capability in ``BOUND_PARAMETERS`` is approved for one exact file, container or command, so a JSON plan has to write
that value down. In a script PAI can follow where a value came from, and two kinds are allowed: a file of the sending
device, and a container ``docker.ps`` named. The user still reads and approves the real value, each time.
"""

from __future__ import annotations

from enum import StrEnum

from pai.planning.references import ref_denied
from pai.planning.script.shell_names import SEND_FILE

LIST_CONTAINERS = "docker.ps"


class BoundValue(StrEnum):
    """What such a value has to be."""

    SENT_FILE = "sent_file"  # a listing on the sending device returned it, or an earlier step made it there
    CONTAINER = "container"  # docker.ps on the same device returned it


#: Everything else stays refused. ``process.kill`` on purpose: a process number can belong to another program a second
#: later. Where a file goes (``to_device``, ``dest_path``) is never a result.
_ALLOWED = {
    (SEND_FILE, "path"): BoundValue.SENT_FILE,
    ("docker.start", "container"): BoundValue.CONTAINER,
    ("docker.stop", "container"): BoundValue.CONTAINER,
    ("docker.restart", "container"): BoundValue.CONTAINER,
}


def bound_value(capability: str, parameter: str) -> BoundValue | None:
    """What a value a script works out for this parameter has to be. ``None`` for a parameter without such a rule."""
    return _ALLOWED.get((capability, parameter))


def refused_in_script(capability: str, parameter: str) -> str | None:
    """Why a script may not work out this parameter from results, ``None`` when it may."""
    return None if bound_value(capability, parameter) is not None else ref_denied(capability, parameter)


__all__ = ["LIST_CONTAINERS", "BoundValue", "bound_value", "refused_in_script"]

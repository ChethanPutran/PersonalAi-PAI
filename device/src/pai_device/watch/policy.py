"""Which files a watch may read and a transfer may read or write.

A watch reads a file on the owner's behalf while nobody is looking, so it follows the same folder rules as the
Files plugin when the user set them, and otherwise a conservative default: the home folder, /tmp, /var/log and
the usual data mounts, minus places that hold secrets.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..path_policy import PathPolicy, has_policy, is_within, resolve

_DEFAULT_ROOTS = ("~", "/tmp", "/var/log", "/mnt", "/media", "/srv", "/data", "/workspace")
_SECRET_DIRS = ("~/.ssh", "~/.gnupg", "~/.aws", "~/.kube", "~/.docker", "~/.config/gcloud", "~/.password-store")
_SYSTEM = ("/etc", "/proc", "/sys", "/root", "/boot", "/dev")


def path_refusal(
    path: str, files_values: Mapping[str, Any] | None = None, capability: str = "files.read"
) -> str | None:
    """``None`` if the file may be used for ``capability`` (files.read by default; files.write also honours the
    Files plugin's read-only setting), else why not in plain words."""
    try:
        real = resolve(path)
    except Exception:  # noqa: BLE001 - any unresolvable path is simply not valid
        return "that path is not valid"
    for d in _SYSTEM:
        if is_within(real, d):
            return f"watching files under {d} is not allowed"
    for d in _SECRET_DIRS:
        if is_within(real, resolve(d)):
            return "that folder holds secrets and cannot be watched"
    if files_values and has_policy(files_values):
        return PathPolicy.from_values(files_values).check(capability, {"path": path})
    if not any(is_within(real, resolve(r)) for r in _DEFAULT_ROOTS):
        return (
            "this folder is not in the default watch folders (home, /tmp, /var/log, /mnt, /srv, /data); "
            "add it to the Files plugin's allowed folders on this device first"
        )
    return None

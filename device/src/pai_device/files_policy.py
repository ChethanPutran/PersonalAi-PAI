"""The strict folder rule for anything that moves a file's content OFF this device (transfers, live log channels).

Stricter than a watch: the Files plugin must be installed and enabled, and only the folders the user allowed in it are
used. There is no default-folder fallback. System folders and the usual secret folders are never used, symlinks are
resolved first, denied folders win and read-only blocks writes. PAI's own storage can be named as ``own_roots`` (the
transfer inbox for received files); denied folders and read-only still apply to it.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Sequence

from .path_policy import PathPolicy
from .watch.policy import path_refusal


def needs_files_plugin(what: str) -> str:
    return f"{what} needs the Files plugin: install and enable it on this device first (Plugins > Files)"


NO_FOLDERS = ("no folder is allowed in the Files plugin on this device yet: add one in the Files plugin "
              "settings first")


def strict_refusal(path: str, values: Optional[Dict[str, Any]], capability: str, installed: bool, *,
                   what: str, own_roots: Sequence[str] = ()) -> Optional[str]:
    """Why ``path`` may not be used for ``capability`` (``files.read`` / ``files.write``), or None."""
    if not installed:
        return needs_files_plugin(what)
    policy = PathPolicy.from_values(values or {})
    allowed = list(policy.allowed) + list(own_roots)
    if not allowed:
        return NO_FOLDERS
    effective = {"allowedPaths": allowed, "deniedPaths": list(policy.denied), "readOnly": policy.read_only}
    refusal = path_refusal(path, effective, capability)
    if refusal and not policy.allowed and not own_roots:
        return NO_FOLDERS
    return refusal

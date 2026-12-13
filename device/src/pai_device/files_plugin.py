"""Which Files plugin this device has: ``files`` (Linux desktop, native) or ``files_server`` (a server device, Python).

Folder rules, transfers, live logs and watches all read "the Files plugin's settings"; they must find them under
whichever id is installed here (the backend's twin of this is ``pai.documents.index.FILES_PLUGIN_IDS``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

FILES_PLUGIN_IDS = ("files", "files_server")


def files_plugin_id(has: Callable[[str], bool]) -> str | None:
    """The installed Files plugin's id, or ``None`` when this device has none."""
    return next((pid for pid in FILES_PLUGIN_IDS if has(pid)), None)


def files_values(has: Callable[[str], bool], configs: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Its settings (what the owner allowed), or ``None`` when there is no such plugin or nothing saved."""
    pid = files_plugin_id(has)
    return configs.get(pid) if pid else None

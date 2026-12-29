"""Why a goal that needs files cannot be planned: no device offers the Files plugin right now.

The planner calls this when it is about to reject a plan. When the real cause is that nothing the user has can work with
files, the user is told which device lacks what, instead of a checker's message about the plan. Wording and
collection only: it never changes a plan, a device or a permission.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from pai.planning.coverage import SAVE_TO_FILE_ISSUE
from pai.planning.device_hint import device_named_by_name, device_named_in

FILES_FAMILY_PREFIX = "files."
_UNAVAILABLE_FILES_CAPABILITY = f"requested capability '{FILES_FAMILY_PREFIX}"  # GoalDecomposer's unknown-id message
_WEB_PLATFORM = "web"  # a browser tab can never have the plugin
_MAX_DEVICES_LISTED = 8
_MAX_NAME_CHARS = 60


class FilesState(StrEnum):
    """What stands between one device and its Files plugin."""

    NOT_INSTALLED = "not_installed"
    TURNED_OFF = "turned_off"
    OFFLINE = "offline"
    BLOCKED = "blocked"


_STATE_TEXT = {
    FilesState.NOT_INSTALLED: "the Files plugin is not installed",
    FilesState.TURNED_OFF: "the Files plugin is installed but turned off",
    FilesState.OFFLINE: "it has the Files plugin but is offline",
    FilesState.BLOCKED: "the Files plugin is on but cannot be used (check its permissions and version)",
}
_STATE_FIX = {
    FilesState.NOT_INSTALLED: "Install the Files plugin on {name} and turn it on",
    FilesState.TURNED_OFF: "Turn on the Files plugin on {name}",
    FilesState.OFFLINE: "Bring {name} back online",
    FilesState.BLOCKED: "Check the Files plugin's permissions and version on {name}",
}


@dataclass(frozen=True)
class DeviceFiles:
    """One device of the user and the state of its Files plugin."""

    id: str
    name: str
    type: str
    state: FilesState


class MissingToolsError(ValueError):
    """No connected device can do what the goal needs. The message is written for the user.

    A ValueError like every other rejected plan, so callers that treat those as fatal are unchanged."""


class DeviceLister(Protocol):
    """The part of the device manager this module reads."""

    async def list_devices(self, user_id: str) -> Sequence[Any]:  # Any: device records, read by attribute
        """The user's registered devices."""


class DevicePluginLister(Protocol):
    """The part of the plugin manager this module reads."""

    async def list_device_plugins(self, device_id: str) -> list[dict[str, Any]]:  # Any: the manager's own row format
        """The plugin records of one device."""


def needs_files(issues: Iterable[str], offered: Collection[str] | None) -> bool:
    """True when every issue comes from having no file capability, and indeed none is offered.

    ``offered`` None = unknown, so nothing is claimed. One other issue is enough to keep the original message."""
    listed = list(issues)
    if offered is None or not listed or any(c.startswith(FILES_FAMILY_PREFIX) for c in offered):
        return False
    return all(i == SAVE_TO_FILE_ISSUE or _UNAVAILABLE_FILES_CAPABILITY in i for i in listed)


async def files_by_device(
    devices: DeviceLister, plugins: DevicePluginLister, user_id: str, online_ids: Collection[str]
) -> list[DeviceFiles]:
    """The state of the Files plugin on each of the user's devices. Empty when it cannot be read."""
    from pai.documents.index import FILES_PLUGIN_IDS  # lazy: documents import the plugin layer

    out: list[DeviceFiles] = []
    try:
        for device in await devices.list_devices(user_id):
            if str(getattr(device, "platform", "") or "").lower() == _WEB_PLATFORM:
                continue
            device_id = str(device.id)
            rows = [
                r
                for r in await plugins.list_device_plugins(device_id)
                if r["plugin_id"] in FILES_PLUGIN_IDS and r["is_installed"]
            ]
            if not rows:
                state = FilesState.NOT_INSTALLED
            elif not any(r["enabled_on_device"] for r in rows):
                state = FilesState.TURNED_OFF
            elif device_id not in online_ids:
                state = FilesState.OFFLINE
            else:
                state = FilesState.BLOCKED
            name = " ".join(str(getattr(device, "name", "") or device_id).split())[:_MAX_NAME_CHARS]
            out.append(DeviceFiles(device_id, name, str(getattr(device, "device_type", "") or ""), state))
    except SQLAlchemyError as exc:
        logger.warning("Could not read which devices have the Files plugin: {}", exc)
        return []
    return out


def missing_files_message(goal: str, devices: Sequence[DeviceFiles]) -> str:
    """What to tell the user: what is missing, on which device, and what to do about it.

    The device the goal names ("on my server") is the one the advice is about, when there is exactly one."""
    lines = ["I can't do this yet: it needs to work with files, and none of your devices can do that right now."]
    if not devices:
        lines.append("Install the Files plugin on a connected device, turn it on, then ask again.")
        return "\n".join(lines)
    lines += [f"- {d.name}: {_STATE_TEXT[d.state]}" for d in devices[:_MAX_DEVICES_LISTED]]
    if len(devices) > _MAX_DEVICES_LISTED:
        lines.append(f"- and {len(devices) - _MAX_DEVICES_LISTED} more")
    known = [{"id": d.id, "name": d.name, "type": d.type} for d in devices]
    named = device_named_by_name(goal, known) or device_named_in(goal, known)
    target = next((d for d in devices if d.id == named), None)
    fix = (
        _STATE_FIX[target.state].format(name=target.name)
        if target is not None
        else "Get the Files plugin working on the device you want to use"
    )
    lines.append(f"{fix}, then ask again.")
    return "\n".join(lines)

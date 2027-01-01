"""The names a script uses for the user's devices and their folders (PAI-ORCH-044, section 4.3)."""

from __future__ import annotations

import keyword
import re
from collections.abc import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from pai.files import DeviceFolders, PathProblem, resolve_path
from pai.files.models import KnownFolder
from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

MAX_NAME_CHARS = 30
_MAX_LABEL_CHARS = 60
_MAX_PATH_CHARS = 160

LAPTOP = "laptop"
DESKTOP = "desktop"
OTHER = "device"
_KIND_OF_TYPE = {
    "server": "server",
    "mobile": "phone",
    "phone": "phone",
    "android": "phone",
    "ios": "phone",
    "tablet": "tablet",
    "laptop": LAPTOP,
    "desktop": DESKTOP,
}
#: A laptop is often reported as a desktop; its name usually tells.
_LAPTOP_NAME = re.compile(r"laptop|notebook|macbook|thinkpad", re.IGNORECASE)
_COMPUTERS = (LAPTOP, DESKTOP)


class ScriptDevice(BaseModel):
    """One device as a script sees it."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="What the script writes: `laptop`")
    other_names: tuple[str, ...] = Field(default=(), description="Names that mean the same device")
    id: str
    label: str = Field(description="The name the user gave it")
    type: str = Field(default="", description="What it reports to be, in lower case: `mobile`")
    online: bool = True
    folders: Mapping[str, str] = Field(default_factory=dict, description="Folder name to its path")
    allowed: tuple[str, ...] = Field(default=(), description="The folders the files tools may use")

    def line(self) -> str:
        """The line of the prompt that describes it. Names and paths are data: one line, cut, boundary tokens escaped."""
        text = f'{self.name}: "{_clean(self.label, _MAX_LABEL_CHARS)}"'
        if not self.online:
            return f"{text}, OFFLINE: nothing can run there now"
        if self.folders:
            text += "; folders: " + ", ".join(
                f"{self.name}.{name} = {_clean(path, _MAX_PATH_CHARS)}" for name, path in self.folders.items()
            )
        if self.allowed:
            text += "; files may be used in: " + ", ".join(_clean(path, _MAX_PATH_CHARS) for path in self.allowed)
        return text


def script_devices(
    online: Sequence[Mapping[str, str]],
    offline: Sequence[Mapping[str, str]],
    folders: Mapping[str, DeviceFolders],
    taken: Iterable[str],
) -> list[ScriptDevice]:
    """Names for the devices. ``taken`` are names that mean something else in a script.

    A device is called by its kind when it is the only one of that kind, else by a name made from its own. Devices that
    are online come first, so an old, switched-off phone does not take the name from the one in use.
    """
    used = set(taken)
    kinds = [_kind(device) for device in online]
    made = []
    for device, kind in zip(online, kinds, strict=True):
        names = [kind] if kinds.count(kind) == 1 and kind != OTHER else []
        made.append(_device(device, names, used, folders.get(device["id"]), is_online=True))
    for device in offline:
        kind = _kind(device)
        made.append(_device(device, [] if kind == OTHER else [kind], used, None, is_online=False))
    return _with_other_names(made, used)


def _device(
    device: Mapping[str, str], wanted: list[str], used: set[str], folders: DeviceFolders | None, *, is_online: bool
) -> ScriptDevice:
    label = device.get("name") or device["id"]
    name = next((name for name in wanted if name not in used), None) or _free_name(identifier(label) or OTHER, used)
    used.add(name)
    return ScriptDevice(
        name=name,
        id=device["id"],
        label=label,
        type=(device.get("type") or "").lower(),
        online=is_online,
        folders=_folder_paths(folders),
        allowed=tuple(folders.allowed_roots) if folders else (),
    )


def _with_other_names(devices: list[ScriptDevice], used: set[str]) -> list[ScriptDevice]:
    """Also accept the device's own name, and both words for the only computer."""
    computers = [device for device in devices if device.name in _COMPUTERS]
    named = []
    for device in devices:
        others = [identifier(device.label)]
        if computers == [device]:
            others += _COMPUTERS
        free = tuple(dict.fromkeys(name for name in others if name and name not in used))
        used.update(free)
        named.append(device.model_copy(update={"other_names": free}))
    return named


def _kind(device: Mapping[str, str]) -> str:
    kind = _KIND_OF_TYPE.get((device.get("type") or "").lower(), OTHER)
    return LAPTOP if kind == DESKTOP and _LAPTOP_NAME.search(device.get("name") or "") else kind


def identifier(text: str) -> str:
    """A name a script can use, made from any text; empty when nothing is left of it."""
    name = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:MAX_NAME_CHARS].strip("_")
    if name[:1].isdigit() or keyword.iskeyword(name):
        name = f"{OTHER}_{name}"[:MAX_NAME_CHARS]
    return name


def _free_name(name: str, used: set[str]) -> str:
    free, number = name, 2
    while free in used:
        ending = f"_{number}"
        free, number = name[: MAX_NAME_CHARS - len(ending)] + ending, number + 1
    return free


def _folder_paths(folders: DeviceFolders | None) -> dict[str, str]:
    """The folders a script can name. One the device did not report is left out, so no name leads nowhere."""
    found: dict[str, str] = {}
    for folder in KnownFolder if folders else ():
        place = (
            resolve_path(folder.value, folders=folders.known, allowed_roots=folders.allowed_roots, device_home=None)
            if folders
            else None
        )
        if place is not None and not isinstance(place, PathProblem):
            found[folder.value] = place.path
    return found


def _clean(text: str, limit: int) -> str:
    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, " ".join(text.split())[:limit]).replace('"', "'")

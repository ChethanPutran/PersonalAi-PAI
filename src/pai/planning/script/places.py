"""What a script reads, as places the user can be asked about once (PAI-ORCH-045, section 4.1).

Worked out from the tasks the compiler made, before anything ran: a path the script wrote, or the folder of the listing a
path comes from. Pure code, no model. A step whose place cannot be told is left out, and then asks by itself.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.common.enums.permission import RiskLevel
from pai.planning.explore import folder_of_look, is_wide, path_parameters, paths_of_look
from pai.planning.models import ScriptCallForm, TaskSpec
from pai.planning.taint import CONDITION
from pai.security.consent.binding import required_keys
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.security.risk.registry import classify_risk

#: Stands for every file tool: a folder that may be read may be listed, searched and read.
FILES = "files"
_TOO_RISKY = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})
#: What a tool without a path reads, as the question says it. Every reading tool that asks has an entry (tested).
_WORDS = {
    "clipboard.read": "the clipboard",
    "contacts.get": "contacts",
    "contacts.search": "contacts",
    "docker.inspect": "details of containers",
    "docker.logs": "logs of containers",
    "git.diff": "changes in git folders",
    "git.log": "the history of git folders",
    "git.show": "changes in git folders",
    "network.check": "whether other computers answer",
    "notifications.read": "notifications",
    "process.list": "running programs",
}


class ReadPlace(BaseModel):
    """One thing a script reads: a folder (or one file) on a device, or everything one tool gives there."""

    model_config = ConfigDict(frozen=True)

    device_id: str
    capability: str = Field(description="`files` for every file tool")
    folder: str | None = Field(default=None, description="None: the whole tool on this device")

    @property
    def text(self) -> str:
        """The place in the words of the question. A path is text of the model: what cannot be seen is shown as ``?``."""
        if self.folder is None:
            return _WORDS.get(self.capability, self.capability)
        return "".join(char if char.isprintable() else "?" for char in self.folder)


class ReadStep(BaseModel):
    """A step of a script and what it reads."""

    model_config = ConfigDict(frozen=True)

    capability: str
    places: frozenset[ReadPlace]
    in_loop: bool = Field(description="It runs more than once, so it would ask more than once")


def may_be_grouped(capability: str) -> bool:
    """Whether one question may cover calls of this capability: it only reads, is below HIGH risk, and no approval of it
    has to name one exact target."""
    return (
        effect_of(capability) is CapabilityEffect.READS
        and classify_risk(capability) not in _TOO_RISKY
        and not required_keys(capability)
    )


def read_steps(tasks: Iterable[TaskSpec]) -> dict[str, ReadStep]:
    """The reading steps of a script whose places are known, by step id.

    Args:
        tasks: The tasks of one script, in the order of the script.
    """
    by_id = {task.id: task for task in tasks}
    found: dict[str, ReadStep] = {}
    for task in by_id.values():
        capability, device = task.capability or "", task.preferred_device
        if task.script is None or device is None or not may_be_grouped(capability):
            continue
        if path_parameters(capability):
            places = {ReadPlace(device_id=device, capability=FILES, folder=f) for f in _folders(task, by_id, set())}
        else:
            places = {ReadPlace(device_id=device, capability=capability)}
        if places:
            in_loop = task.script.form is ScriptCallForm.EACH
            found[task.id] = ReadStep(capability=capability, places=frozenset(places), in_loop=in_loop)
    return found


def place_of(
    device_id: str | None, capability: str, parameters: Mapping[str, Any], places: Iterable[ReadPlace]
) -> ReadPlace | None:
    """The one of ``places`` this call stays inside with everything it reads, or None."""
    here = [place for place in places if place.device_id == device_id]
    if not path_parameters(capability):
        return next((place for place in here if place.capability == capability), None)
    folders = {place.folder: place for place in here if place.capability == FILES and place.folder is not None}
    # the widest first, so that a folder answers for everything in it
    folder = folder_of_look(capability, parameters, sorted(folders, key=len))
    return folders[folder] if folder is not None else None


def without_inner(places: Iterable[ReadPlace]) -> list[ReadPlace]:
    """The places without those inside another one, in a fixed order."""
    every = sorted(set(places), key=lambda p: (p.device_id, p.capability, p.folder or ""))
    return [place for place in every if not any(_is_inside(place, other) for other in every)]


def only_known_values(tainted: Iterable[str], capability: str) -> bool:
    """Whether everything untrusted in a call is covered by the answer about its place.

    That is a path (the script runner let it through because a listing of that device returned it, and ``place_of`` checks
    that it is in the folder) and whether the call is made at all. Any other untrusted value has to be looked at."""
    return set(tainted) <= {*path_parameters(capability), CONDITION}


def _folders(task: TaskSpec, tasks: Mapping[str, TaskSpec], seen: set[str]) -> set[str]:
    """The paths a file step reads, or the folders of the listings its path can come from."""
    seen.add(task.id)
    script, capability = task.script, task.capability or ""
    if script is None:  # pragma: no cover - the caller only asks for steps of a script
        return set()
    if not set(script.computed) & set(path_parameters(capability)):
        return {path for path in paths_of_look(capability, task.parameters) or () if not is_wide(path)}
    sources = (tasks[step] for step in script.reads if step in tasks and step not in seen)
    return {
        folder
        for source in sources
        if path_parameters(source.capability or "") and source.preferred_device == task.preferred_device
        for folder in _folders(source, tasks, seen)
    }


def _is_inside(place: ReadPlace, other: ReadPlace) -> bool:
    if place == other or place.folder is None or other.folder is None:
        return False
    return place.device_id == other.device_id and place.folder.startswith(f"{other.folder.rstrip('/')}/")

"""Which device a data-bound step runs on: the device ladder (design PAI-PLG-015, 5.9).

A step that names a file, folder or place ("what is in my Downloads?") is *data-bound*: the data lives on one device, so
choosing the device is a question of meaning, not of capacity. Resource scoring never applies to it. The ladder is
pure and runs in the planner (where the goal and the requesting device are known) and again in the task manager for a
step nobody pinned (schedules, agents, hand-built plans).

Order, first match wins: the device the user named; the device a saved place belongs to; the device the request came
from; the only candidate; otherwise ask. There is deliberately NO "default device for file requests" setting.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# Parameters that carry a path or a folder name. Mirrors ``pai.security.scopes.filesystem.PATH_KEYS`` (kept apart so this
# module stays free of the security package, which imports ``pai.files``).
PATH_PARAMETERS = frozenset({"path", "outputPath", "output_path", "source", "destination", "other"})


class DeviceChosenBy(StrEnum):
    """Why a device was chosen; stored on the step (``metadata["device_chosen_by"]``) and shown in the trace."""

    NAMED = "named"  # the goal or the plan named the device (or a kind of device with exactly one match)
    PLACE = "place"  # a saved place belongs to one device
    REQUESTER = "requester"  # the request came from a device that can do the step
    ONLY = "only"  # one device can do it
    ASKED = "asked"  # the user answered "which device?"


class DeviceCandidate(BaseModel):
    """A device that can run the step."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str


class DeviceChoice(BaseModel):
    """The ladder picked a device."""

    model_config = ConfigDict(frozen=True)

    device_id: str
    by: DeviceChosenBy


class NeedsDeviceChoice(BaseModel):
    """More than one device could do it and nothing says which: the user has to pick."""

    model_config = ConfigDict(frozen=True)

    candidates: list[DeviceCandidate] = Field(default_factory=list)

    @property
    def options(self) -> list[str]:
        """The device names offered as answers."""
        return [c.name for c in self.candidates]


def has_path_parameter(names: Iterable[str]) -> bool:
    """True when any of the parameter names carries a path or a folder."""
    return any(n in PATH_PARAMETERS for n in names)


def is_data_bound(schema: Mapping[str, Any] | None) -> bool:
    """True when a capability's parameter schema has a path or folder parameter (derived from the manifest, never from
    the plugin id, so every plugin that uses files gets the same treatment)."""
    props = schema.get("properties") if isinstance(schema, Mapping) else None
    return isinstance(props, Mapping) and has_path_parameter(props)


def choose_device(
    candidates: Sequence[DeviceCandidate],
    *,
    named: str | None = None,
    place_device: str | None = None,
    requester: str | None = None,
) -> DeviceChoice | NeedsDeviceChoice | None:
    """Walk the ladder over the devices that can run the step.

    ``None`` when there are no candidates (the caller reports "no device offers this"). A named or place device that is
    not among the candidates is never replaced silently: the answer is a question over the candidates that are left.
    """
    ids = [c.id for c in candidates]
    if not ids:
        return None
    if named is not None and named in ids:
        return DeviceChoice(device_id=named, by=DeviceChosenBy.NAMED)
    if named is None and place_device is not None and place_device in ids:
        return DeviceChoice(device_id=place_device, by=DeviceChosenBy.PLACE)
    if named is None and place_device is None:
        if requester is not None and requester in ids:
            return DeviceChoice(device_id=requester, by=DeviceChosenBy.REQUESTER)
        if len(ids) == 1:
            return DeviceChoice(device_id=ids[0], by=DeviceChosenBy.ONLY)
    return NeedsDeviceChoice(candidates=list(candidates))

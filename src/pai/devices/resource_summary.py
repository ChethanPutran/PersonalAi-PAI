"""The owner-readable summary of a device's latest resource figures (``GET /devices/{id}/resources/latest``).

The admin view returns the whole sample and history; this is the few figures an app shows on a device card. It never
invents a value: a figure the device did not report stays ``None``, and a device that does not share (or has not
reported lately) says so through :class:`ResourceState` instead of showing zeros.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class ResourceState(StrEnum):
    """Whether the figures can be trusted as current."""

    LIVE = "live"  # a recent heartbeat brought them
    STALE = "stale"  # the last heartbeat is old: the figures are the last known, not current
    UNAVAILABLE = "unavailable"  # sharing is on but nothing has been reported yet
    OFF = "off"  # the owner switched resource reporting off for this device


class DeviceResourcesOut(BaseModel):
    """What the owner sees about one device's load."""

    device_id: str
    state: ResourceState
    sharing: bool
    age_seconds: float | None = None
    cpu_percent: float | None = None
    memory_used_pct: float | None = None
    disk_used_pct: float | None = None
    battery_percent: float | None = None
    charging: bool | None = None
    network_kind: str | None = None


def summarize_resources(device_id: str, sharing: bool, latest: dict[str, Any] | None) -> DeviceResourcesOut:
    """Build the summary from the service's ``latest`` sample (already sanitized) and the owner's sharing switch."""
    if not sharing:
        return DeviceResourcesOut(device_id=device_id, state=ResourceState.OFF, sharing=False)
    if latest is None:
        return DeviceResourcesOut(device_id=device_id, state=ResourceState.UNAVAILABLE, sharing=True)
    battery = latest.get("battery") or {}
    return DeviceResourcesOut(
        device_id=device_id,
        state=ResourceState.STALE if latest.get("stale") else ResourceState.LIVE,
        sharing=True,
        age_seconds=latest.get("age_seconds"),
        cpu_percent=(latest.get("cpu") or {}).get("percent"),
        memory_used_pct=(latest.get("memory") or {}).get("used_pct"),
        disk_used_pct=(latest.get("disk") or {}).get("used_pct"),
        battery_percent=battery.get("percent"),
        charging=battery.get("charging"),
        network_kind=(latest.get("network") or {}).get("kind"),
    )

"""Built-in capability: list the user's own devices (so "what devices do I have connected?" has an answer)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_plugins import BuiltinPlugin

if TYPE_CHECKING:
    from pai.devices.manager import DeviceManager


def build_device_capabilities(device_manager: DeviceManager) -> list[BuiltinCapability]:
    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        if not user_id:
            raise ValueError("device.list needs a signed-in user")
        only_online = bool(params.get("online_only", False))
        out: list[dict[str, Any]] = []
        for d in await device_manager.list_devices(user_id):  # the caller's devices only
            # A phone/desktop has a live socket; a browser has none and counts as online while its heartbeats are fresh.
            online = (
                bool(await device_manager.is_connected(d.id)) or str(getattr(d.status, "value", d.status)) == "online"
            )
            if only_online and not online:
                continue
            out.append(
                {
                    "id": d.id,
                    "name": d.name,
                    "online": online,
                    "platform": str(getattr(d.platform, "value", d.platform)),
                    "device_type": str(getattr(d.device_type, "value", d.device_type)),
                    "os_version": d.os_version or None,
                    "app_version": d.app_version or None,
                    "last_seen": d.last_seen.isoformat() if d.last_seen else None,
                    "capability_count": len(d.capabilities or []),
                }
            )
        out.sort(key=lambda x: (not x["online"], (x["name"] or "").lower()))
        return {"devices": out, "total": len(out), "online": sum(1 for x in out if x["online"])}

    return [
        BuiltinCapability(
            id="device.list",
            description=(
                "List the devices signed in to the user's PAI account (phones, computers, browsers) with "
                "whether each is online now, its platform, OS and last seen. Use for 'what devices do I "
                "have connected / online'. Not for battery or storage (use device.info)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "online_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Only devices that are online right now.",
                    }
                },
            },
            output={
                "type": "object",
                "properties": {
                    "devices": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "name": {"type": "string"},
                                "online": {"type": "boolean"},
                                "platform": {"type": "string"},
                                "device_type": {"type": "string"},
                                "os_version": {"type": "string"},
                                "app_version": {"type": "string"},
                                "last_seen": {"type": "string"},
                                "capability_count": {"type": "integer"},
                            },
                        },
                    },
                    "total": {"type": "integer"},
                    "online": {"type": "integer"},
                },
            },
            handler=_list,
        ),
    ]


PLUGIN = BuiltinPlugin(
    id="device",
    title="Devices",
    summaries={"device": "List the user's devices (phones, computers, servers) and whether they are online"},
    requires=("device_manager",),
    trusted_output=("device.list",),
    build=lambda deps: build_device_capabilities(deps["device_manager"]),
)

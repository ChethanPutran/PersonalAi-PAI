"""The fake fleet the scenario tests plan against: a server, a laptop and a phone, each with the plugins it really has.

Plugin ids and capabilities come from ``plugin_registry/plugins`` (the real manifests); the built-in families come from
``builtin_catalog.json`` (regenerate it with ``scripts/export_planner_catalog.py`` after changing a built-in). Only the
device list and the per-device "installed and enabled" state are stood in.
"""

from __future__ import annotations

from pathlib import Path

from pai.planning.planner import Planner
from tests.planning.live import harness

SERVER = "5e5e5e5e-1111-4222-8333-444444444444"
LAPTOP = "1a1a1a1a-1111-4222-8333-444444444444"
PHONE = "9f9f9f9f-1111-4222-8333-444444444444"
WEB = "web-session-no-device"  # a request that did not come from any of the user's devices

NAMES = {SERVER: "catanzaro", LAPTOP: "Amy Laptop", PHONE: "MobilePhone"}
BY_KEY = {"server": SERVER, "laptop": LAPTOP, "phone": PHONE, "web": WEB}

# id, name, type, enabled plugin ids, platform
FLEET = (
    (
        SERVER,
        NAMES[SERVER],
        "server",
        ("browser_linux", "files_server", "shell_server", "system_server", "git_server", "docker_server"),
        "linux",
    ),
    (
        LAPTOP,
        NAMES[LAPTOP],
        "desktop",
        ("files", "shell", "desktop", "camera_linux", "computer_control_linux", "input", "screen"),
        "linux",
    ),
    (
        PHONE,
        NAMES[PHONE],
        "mobile",
        (
            "files_android",
            "camera_android",
            "location",
            "contacts",
            "phone",
            "device_info",
            "computer_control_android",
        ),
        "android",
    ),
)

# What the user switched on: every device plugin above, plus the backend's own families that start off.
BUILTIN_FAMILIES = {"agent", "web_search", "maps", "notes", "documents"}
USER_PLUGINS = BUILTIN_FAMILIES | {p for device in FLEET for p in device[3]}

# What each device reports about its folders (what the app and pai-device send), as the planner is told.
LAYOUT = {
    SERVER: {"allowed": ["/data/pai", "/tmp/pai"], "known": {"home": "/home/pai"}},
    LAPTOP: {
        "allowed": ["/home/amy"],
        "known": {
            "home": "/home/amy",
            "downloads": "/home/amy/Downloads",
            "documents": "/home/amy/Documents",
            "pictures": "/home/amy/Pictures",
        },
    },
    PHONE: {
        "allowed": ["/storage/emulated/0"],
        "known": {
            "downloads": "/storage/emulated/0/Download",
            "documents": "/storage/emulated/0/Documents",
            "pictures": "/storage/emulated/0/Pictures",
            "root": "/storage/emulated/0",
        },
    },
}


def devices_offering(capability: str) -> set[str]:
    """Ids of the fleet's devices that have a plugin providing `capability` (from the real manifests)."""
    import json

    plugins = set()
    for manifest in (harness.ROOT / "plugin_registry" / "plugins").glob("*/*/*/manifest.json"):
        declared = json.loads(manifest.read_text())
        if capability in {c["id"] for c in declared.get("capabilities", [])}:
            plugins.add(declared["id"])  # not the folder: `files/<version>/android` holds `files_android`
    return {device[0] for device in FLEET if plugins & set(device[3])}


async def folder_facts(_user_id: str, device_id: str, plugin_id: str):
    """What the app would hand the planner for one device: the owner's allowed folders and what it reported."""
    from pai.files import DeviceFolders, KnownFolder, KnownFolders

    layout = LAYOUT[device_id]
    known = KnownFolders(folders={KnownFolder(k): v for k, v in layout["known"].items()})
    return DeviceFolders(
        device_id=device_id, name=NAMES[device_id], plugin_id=plugin_id, allowed_roots=layout["allowed"], known=known
    )


async def build_fleet_planner(tmp: Path, retrieval: str = "hybrid") -> Planner:
    """The real planner over the fleet. ``hybrid`` retrieval is what the deployed server runs
    (``orchestration.capability_retrieval_mode``), so the model sees the same shortlist it would in production."""
    planner = await harness.build_planner(tmp, devices=FLEET, user_plugins=USER_PLUGINS, retrieval=retrieval)
    planner.goal_decomposer.folder_facts = folder_facts
    return planner

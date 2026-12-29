"""The built-in `maps` plugin, declared: its catalog entry (the user turns it on in Settings > Plugins) and family.

Handlers: `pai.maps.handlers`.
"""

from __future__ import annotations

from pai.maps.handlers import build_maps_capabilities
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.manifest_models import PluginRuntime
from pai.version import RUNTIME_VERSION

MAPS_PLUGIN_ID = "maps"
MAPS_CAPABILITIES = (
    "maps.geocode",
    "maps.reverse_geocode",
    "maps.search_places",
    "maps.search_nearby",
    "maps.get_place_details",
    "maps.get_directions",
    "maps.get_route_options",
    "maps.calculate_eta",
    "maps.calculate_distance",
    "maps.get_static_map",
)


def maps_plugin_info() -> PluginInfo:
    return PluginInfo(
        id=MAPS_PLUGIN_ID,
        name="Maps",
        version="1.0.0",
        description="Find addresses and places, get directions, travel times and distances. Provided by the PAI backend; "
        "the map provider is set by the admin. It works on coordinates or addresses you give it, never on a device's GPS.",
        type=PluginLanguage.PYTHON,
        runtimeKind=RuntimeKind.SERVER,
        runtimeSpec=PluginRuntime(kind=RuntimeKind.SERVER, nativeModule="pai.maps", minPaiVersion=RUNTIME_VERSION),
        capabilities=list(MAPS_CAPABILITIES),
        requiresConfirmation=False,
        builtin=True,
    )


PLUGIN = BuiltinPlugin(
    id="maps",
    title="Maps",
    summaries={"maps": "Find places and addresses, places nearby, directions, distances and travel times"},
    requires=("maps",),
    info=maps_plugin_info,
    build=lambda deps: build_maps_capabilities(deps["maps"], timezone=deps.get("timezone", "UTC")),
    # The planner prompt shows the maps rules only when a maps capability is shown (PAI-ORCH-034 phase 4), so a goal
    # worded without "map" ("how far is it to walk from A to B") must still reach this family through retrieval.
    keywords="map maps distance far walk walking drive driving route routes directions travel trip eta commute near "
    "nearby place places address restaurant cafe km kilometres miles",
)

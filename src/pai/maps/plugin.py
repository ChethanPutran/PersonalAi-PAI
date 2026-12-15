"""Catalog entry + capabilities of the built-in ``maps`` plugin (the user turns it on in Settings > Plugins)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pai.orchestration.builtin_capabilities import BuiltinCapability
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


_POINT = {
    "description": (
        'Either {"lat": number, "lng": number} or an address / place name as text. A whole location.get result '
        "(it carries latitude and longitude) or one place of a search result works too."
    ),
    "anyOf": [
        {
            "type": "object",
            "properties": {"lat": {"type": "number"}, "lng": {"type": "number"}},
            "required": ["lat", "lng"],
        },
        {"type": "string"},
    ],
}
_MODE = {"type": "string", "enum": ["driving", "walking", "cycling"], "description": "Default driving."}
_PLACE = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "address": {"type": "string"},
        "lat": {"type": "number"},
        "lng": {"type": "number"},
        "id": {"type": "string"},
        "distance_m": {"type": "number"},
    },
}
_PLACES_OUT = {
    "type": "object",
    "properties": {"provider": {"type": "string"}, "results": {"type": "array", "items": _PLACE}},
}
_ROUTE_OUT = {
    "type": "object",
    "properties": {
        "distance_m": {"type": "number"},
        "duration_s": {"type": "number"},
        "distance": {"type": "string"},
        "duration": {"type": "string"},
        "summary": {
            "type": "string",
            "description": "the route in one line (distance, time, road): the field to put in a note or message",
        },
    },
}


_N = {"type": "number"}
_S = {"type": "string"}
_LATLNG = {"type": "object", "properties": {"lat": _N, "lng": _N}}
_PLACE_ANY: dict[str, Any] = {
    "type": "object",
    "properties": {"name": _S, "address": _S, "lat": _N, "lng": _N, "id": _S},
    "additionalProperties": True,
}
#: results of the capabilities that had no declared shape (checked against the real service in tests/maps/test_maps.py)
_EXTRA_OUTPUTS: dict[str, Any] = {
    "maps.reverse_geocode": {
        "type": "object",
        "properties": {
            "provider": _S,
            "point": _LATLNG,
            "place": {"description": "the nearest place (object), or null when there is none"},
        },
    },
    "maps.get_place_details": {
        "type": "object",
        "properties": {
            "provider": _S,
            "place": {**_PLACE_ANY, "properties": {**_PLACE_ANY["properties"], "map_link": _S}},
            "note": _S,
        },
    },
    "maps.get_route_options": {
        "type": "object",
        "properties": {
            "provider": _S,
            "mode": _S,
            "origin": _PLACE_ANY,
            "destination": _PLACE_ANY,
            "routes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "option": {"type": "integer"},
                        "distance_m": _N,
                        "distance": _S,
                        "duration_s": _N,
                        "duration": _S,
                        "via": _S,
                    },
                },
            },
        },
    },
    "maps.calculate_distance": {
        "type": "object",
        "properties": {
            "straight_line_m": _N,
            "straight_line": _S,
            "bearing": _S,
            "mode": _S,
            "note": _S,
            "rough_duration": _S,
            "route_distance_m": _N,
            "route_distance": _S,
            "duration": _S,
            "provider": _S,
        },
    },
    "maps.get_static_map": {
        "type": "object",
        "properties": {"center": _LATLNG, "address": _S, "zoom": {"type": "integer"}, "map_link": _S, "note": _S},
    },
}


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


def build_maps_capabilities(service: Any, *, timezone: str = "UTC") -> list[BuiltinCapability]:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        tz = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        tz = ZoneInfo("UTC")

    def cap(
        id_: str,
        desc: str,
        params: dict[str, Any],
        handler: Callable[..., Awaitable[Any]],
        output: dict[str, Any] | None = None,
    ) -> BuiltinCapability:
        return BuiltinCapability(
            id=id_,
            description=desc,
            parameters=params,
            handler=handler,
            output=output or _EXTRA_OUTPUTS.get(id_),
            timeout_seconds=40,
        )

    async def geocode(p: dict[str, Any], **_: Any) -> Any:
        return await service.geocode(p.get("address") or p.get("query") or "", p.get("limit"))

    async def reverse(p: dict[str, Any], **_: Any) -> Any:
        return await service.reverse_geocode(p.get("lat"), p.get("lng"))

    async def search(p: dict[str, Any], **_: Any) -> Any:
        return await service.search_places(p.get("query") or "", p.get("near"), p.get("radius_m"), p.get("limit"))

    async def nearby(p: dict[str, Any], **_: Any) -> Any:
        return await service.search_nearby(
            p.get("location"), p.get("category") or "", p.get("radius_m"), p.get("limit")
        )

    async def details(p: dict[str, Any], **_: Any) -> Any:
        return await service.place_details(p.get("place_id") or "")

    async def directions(p: dict[str, Any], **_: Any) -> Any:
        return await service.directions(p.get("origin"), p.get("destination"), p.get("mode"))

    async def options(p: dict[str, Any], **_: Any) -> Any:
        return await service.route_options(p.get("origin"), p.get("destination"), p.get("mode"))

    async def eta(p: dict[str, Any], **_: Any) -> Any:
        return await service.eta(p.get("origin"), p.get("destination"), p.get("mode"), p.get("departure"), tz)

    async def distance(p: dict[str, Any], **_: Any) -> Any:
        return await service.distance(p.get("origin"), p.get("destination"), p.get("mode"), bool(p.get("by_route")))

    async def view(p: dict[str, Any], **_: Any) -> Any:
        return await service.map_view(p.get("location"), p.get("zoom"))

    lim = {"type": "integer", "minimum": 1, "maximum": 20}
    rad = {
        "type": "integer",
        "minimum": 50,
        "description": "Metres around the point (default 1000, capped by the admin).",
    }
    trip = {"origin": _POINT, "destination": _POINT, "mode": _MODE}
    return [
        cap(
            "maps.geocode",
            "Turn an address or place name into coordinates (best matches first).",
            _obj({"address": {"type": "string"}, "limit": lim}, ["address"]),
            geocode,
            _PLACES_OUT,
        ),
        cap(
            "maps.reverse_geocode",
            "Turn coordinates into the nearest address.",
            _obj({"lat": {"type": "number"}, "lng": {"type": "number"}}, ["lat", "lng"]),
            reverse,
        ),
        cap(
            "maps.search_places",
            "Search places by name or kind ('pizza', 'City Library'), nearest first when `near` is given.",
            _obj({"query": {"type": "string"}, "near": _POINT, "radius_m": rad, "limit": lim}, ["query"]),
            search,
            _PLACES_OUT,
        ),
        cap(
            "maps.search_nearby",
            "List places of one category (restaurant, cafe, pharmacy, fuel, atm, hotel, park...) around a point, nearest first.",
            _obj(
                {"location": _POINT, "category": {"type": "string"}, "radius_m": rad, "limit": lim},
                ["location", "category"],
            ),
            nearby,
            _PLACES_OUT,
        ),
        cap(
            "maps.get_place_details",
            "Details of one place by the id a place search returned (opening hours, phone, website when known).",
            _obj({"place_id": {"type": "string"}}, ["place_id"]),
            details,
        ),
        cap(
            "maps.get_directions",
            "Turn-by-turn directions between two places, with distance and typical travel time.",
            _obj(trip, ["origin", "destination"]),
            directions,
            _ROUTE_OUT,
        ),
        cap(
            "maps.get_route_options",
            "Compare alternative routes (distance and time) between two places.",
            _obj(trip, ["origin", "destination"]),
            options,
        ),
        cap(
            "maps.calculate_eta",
            "Travel time and the arrival time for a trip leaving now or at `departure` (ISO date-time).",
            _obj({**trip, "departure": {"type": "string"}}, ["origin", "destination"]),
            eta,
            _ROUTE_OUT,
        ),
        cap(
            "maps.calculate_distance",
            "Distance between two places: straight line by default, along roads with `by_route`.",
            _obj({**trip, "by_route": {"type": "boolean"}}, ["origin", "destination"]),
            distance,
        ),
        cap(
            "maps.get_static_map",
            "A link that opens the map at a place (no image is produced).",
            _obj({"location": _POINT, "zoom": {"type": "integer", "minimum": 1, "maximum": 19}}, ["location"]),
            view,
        ),
    ]


from pai.orchestration.builtin_plugins import BuiltinPlugin  # noqa: E402  (declared last: the factory is above)

PLUGIN = BuiltinPlugin(
    id="maps",
    title="Maps",
    requires=("maps",),
    info=maps_plugin_info,
    build=lambda deps: build_maps_capabilities(deps["maps"], timezone=deps.get("timezone", "UTC")),
    # The planner prompt shows the maps rules only when a maps capability is shown (PAI-ORCH-034 phase 4), so a goal
    # worded without "map" ("how far is it to walk from A to B") must still reach this family through retrieval.
    keywords="map maps distance far walk walking drive driving route routes directions travel trip eta commute near "
    "nearby place places address restaurant cafe km kilometres miles",
)

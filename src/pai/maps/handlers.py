"""The capabilities of the built-in ``maps`` plugin: handlers and schemas (declared in ``pai.maps.plugin``)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pai.common.extent import MAY_BE_PART
from pai.orchestration.builtin_capabilities import BuiltinCapability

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
    "properties": {**MAY_BE_PART, "provider": {"type": "string"}, "results": {"type": "array", "items": _PLACE}},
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

    lim = {
        "type": "integer",
        "minimum": 1,
        "maximum": 20,
        "description": "Most places to return; the default and the upper limit are set by the admin (5 unless "
        "changed).",
    }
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
            _obj(
                {
                    "address": {
                        "type": "string",
                        "description": "The address or place name to look up, e.g. '10 Main Street, Springfield'.",
                    },
                    "limit": lim,
                },
                ["address"],
            ),
            geocode,
            _PLACES_OUT,
        ),
        cap(
            "maps.reverse_geocode",
            "Turn coordinates into the nearest known address or place; `place` is null when none is known there.",
            _obj(
                {
                    "lat": {"type": "number", "description": "Latitude in decimal degrees, -90 to 90."},
                    "lng": {"type": "number", "description": "Longitude in decimal degrees, -180 to 180."},
                },
                ["lat", "lng"],
            ),
            reverse,
        ),
        cap(
            "maps.search_places",
            "Search places by name or kind ('pizza', 'City Library'), nearest first when `near` is given.",
            _obj(
                {
                    "query": {
                        "type": "string",
                        "description": "Name or kind of place to find, e.g. 'pizza' or 'City Library'.",
                    },
                    "near": _POINT,
                    "radius_m": rad,
                    "limit": lim,
                },
                ["query"],
            ),
            search,
            _PLACES_OUT,
        ),
        cap(
            "maps.search_nearby",
            "List places of one category (restaurant, cafe, pharmacy, fuel, atm, hotel, park, mall, clothes, shoes, cinema...) around a point, nearest first.",
            _obj(
                {
                    "location": _POINT,
                    "category": {
                        "type": "string",
                        "description": "One plain category word, e.g. restaurant, cafe, pharmacy, fuel, atm, hotel, "
                        "park.",
                    },
                    "radius_m": rad,
                    "limit": lim,
                },
                ["location", "category"],
            ),
            nearby,
            _PLACES_OUT,
        ),
        cap(
            "maps.get_place_details",
            "Details of one place by the id a place search returned (opening hours, phone, website when known). Maps "
            "have no ratings, reviews or prices: look those up with web.search and say so.",
            _obj(
                {
                    "place_id": {
                        "type": "string",
                        "description": "The `id` of one place from an earlier maps search or geocode, passed "
                        "unchanged.",
                    }
                },
                ["place_id"],
            ),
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
            _obj(
                {
                    **trip,
                    "departure": {
                        "type": "string",
                        "description": "Start time like 2026-12-10T08:30, in the server's configured time zone when "
                        "it has no offset; default now.",
                    },
                },
                ["origin", "destination"],
            ),
            eta,
            _ROUTE_OUT,
        ),
        cap(
            "maps.calculate_distance",
            "Distance between two places: straight line by default, along roads with `by_route`.",
            _obj(
                {
                    **trip,
                    "by_route": {
                        "type": "boolean",
                        "description": "true: distance and time along roads; false (default): straight line and a "
                        "rough time.",
                    },
                },
                ["origin", "destination"],
            ),
            distance,
        ),
        cap(
            "maps.get_static_map",
            "A link that opens the map at a place (no image is produced).",
            _obj(
                {
                    "location": _POINT,
                    "zoom": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 19,
                        "description": "Map zoom from 1 (whole world) to 19 (single street); default 15.",
                    },
                },
                ["location"],
            ),
            view,
        ),
    ]

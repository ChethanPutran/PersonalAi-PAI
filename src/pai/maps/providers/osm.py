"""OpenStreetMap stack, no key: Nominatim (geocoding, places, details), Overpass (nearby), OSRM (routes).
Point ``nominatim_url`` / ``overpass_url`` / ``osrm_url`` at your own servers for heavy use: the public ones are a courtesy
(Nominatim allows one request per second, which this client keeps)."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from pai.maps.geo import MapsError, Point, haversine_m, point
from pai_providers import ProviderFailure

from .base import MapsProvider, Place, Route, Step

NOMINATIM = "https://nominatim.openstreetmap.org"
OVERPASS = "https://overpass-api.de/api/interpreter"
OSRM_PUBLIC = {
    "driving": "https://router.project-osrm.org",
    "walking": "https://routing.openstreetmap.de/routed-foot",
    "cycling": "https://routing.openstreetmap.de/routed-bike",
}
_PROFILE = {"driving": "driving", "walking": "walking", "cycling": "cycling"}
USER_AGENT = (
    "PAI-maps/1.0 (personal assistant)"  # the OSM usage policy wants an identifying agent; nothing personal in it
)

# friendly category -> OSM tag
CATEGORIES: dict[str, str] = {
    "restaurant": "amenity=restaurant",
    "cafe": "amenity=cafe",
    "bar": "amenity=bar",
    "fast_food": "amenity=fast_food",
    "pharmacy": "amenity=pharmacy",
    "hospital": "amenity=hospital",
    "clinic": "amenity=clinic",
    "doctor": "amenity=doctors",
    "dentist": "amenity=dentist",
    "atm": "amenity=atm",
    "bank": "amenity=bank",
    "fuel": "amenity=fuel",
    "petrol": "amenity=fuel",
    "parking": "amenity=parking",
    "toilets": "amenity=toilets",
    "charging_station": "amenity=charging_station",
    "school": "amenity=school",
    "library": "amenity=library",
    "post_office": "amenity=post_office",
    "police": "amenity=police",
    "supermarket": "shop=supermarket",
    "grocery": "shop=convenience",
    "bakery": "shop=bakery",
    "mall": "shop=mall",
    "hotel": "tourism=hotel",
    "museum": "tourism=museum",
    "attraction": "tourism=attraction",
    "park": "leisure=park",
    "gym": "leisure=fitness_centre",
    "bus_stop": "highway=bus_stop",
    "train_station": "railway=station",
    "clothes": "shop=clothes",
    "shoes": "shop=shoes",
    "electronics": "shop=electronics",
    "books": "shop=books",
    "jewelry": "shop=jewelry",
    "furniture": "shop=furniture",
    "cinema": "amenity=cinema",
    "theatre": "amenity=theatre",
    "place_of_worship": "amenity=place_of_worship",
    "marketplace": "amenity=marketplace",
    "fire_station": "amenity=fire_station",
    "car_wash": "amenity=car_wash",
}
#: Other words for a category above: a model writes "clothing store" and "shopping mall".
_ALIASES = {
    "clothing": "clothes",
    "clothes_shop": "clothes",
    "shoe": "shoes",
    "shopping_mall": "mall",
    "shopping_centre": "mall",
    "shopping_center": "mall",
    "railway_station": "train_station",
    "metro_station": "train_station",
    "movie_theater": "cinema",
    "movie_theatre": "cinema",
    "electronics_store": "electronics",
    "book": "books",
    "jewellery": "jewelry",
    "gas_station": "fuel",
    "petrol_pump": "fuel",
    "grocery_store": "grocery",
}
_SAFE = re.compile(r"^[a-z0-9_]{1,40}$")
_OSM_ID = re.compile(r"(node|way|relation)/(\d{1,15})")
#: OSRM answer codes that mean "this input", not "the server": another provider would refuse it too
_OSRM_INPUT_CODES = frozenset(
    {
        "InvalidUrl",
        "InvalidService",
        "InvalidVersion",
        "InvalidOptions",
        "InvalidQuery",
        "InvalidValue",
        "NoSegment",
        "TooBig",
    }
)


def _category_word(category: str) -> str:
    """The word a category is looked up by: "Clothing stores" and "clothing_shop" are both ``clothes``."""
    c = re.sub(r"[\s-]+", "_", (category or "").strip().lower())
    for word in (c, re.sub(r"_(?:stores?|shops?)$", "", c)):
        for form in (word, word.removesuffix("s")):
            found = _ALIASES.get(form, form)
            if found in CATEGORIES:
                return found
    return c


def category_tag(category: str) -> str:
    c = _category_word(category)
    if c in CATEGORIES:
        return CATEGORIES[c]
    if _SAFE.match(c):
        return f"amenity={c}"  # only plain words ever reach the query: nothing to inject
    raise MapsError("category must be a plain word such as restaurant, cafe, pharmacy, fuel, atm, hotel, park.")


class _Gate:
    """At most one request per ``gap`` seconds (Nominatim's public policy)."""

    def __init__(self, gap: float) -> None:
        self.gap, self._last = gap, 0.0
        self._lock: asyncio.Lock | None = None

    async def wait(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            delay = self._last + self.gap - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


_nominatim_gate = _Gate(1.1)


def _split_name(item: dict[str, Any]) -> str:
    return (item.get("name") or str(item.get("display_name", "")).split(",")[0] or "").strip()


def _place(item: dict[str, Any]) -> Place:
    t = str(item.get("osm_type") or "")
    pid = f"{t}/{item['osm_id']}" if t and item.get("osm_id") else ""
    return Place(
        _split_name(item),
        point(item["lat"], item["lon"]),
        str(item.get("display_name", "")),
        pid,
        str(item.get("type") or item.get("category") or ""),
    )


class OSM(MapsProvider):
    name = "osm"

    def url_settings(self) -> dict[str, str | None]:
        return {f"{k}_url": self.urls.get(k) for k in ("nominatim", "overpass", "osrm")}

    def owns_place_id(self, place_id: str) -> bool:
        return _OSM_ID.fullmatch(place_id.strip()) is not None

    def _nominatim(self) -> str:
        return (self.urls.get("nominatim") or NOMINATIM).rstrip("/")

    async def _nom(self, path: str, params: dict[str, Any]) -> Any:
        if self._nominatim() == NOMINATIM:
            await _nominatim_gate.wait()
        r = await self._request(
            "GET",
            f"{self._nominatim()}/{path}",
            params={"format": "jsonv2", "accept-language": self.language, **params},
            headers={"User-Agent": USER_AGENT},
        )
        return r.json()

    async def _geocode(self, query: str, limit: int) -> list[Place]:
        return [_place(x) for x in await self._nom("search", {"q": query, "limit": limit})]

    async def _reverse(self, p: Point) -> Place | None:
        d = await self._nom("reverse", {"lat": p.lat, "lon": p.lng, "zoom": 18})
        if not isinstance(d, dict) or d.get("error") or "lat" not in d:
            return None
        return _place(d)

    async def _search(self, query: str, limit: int, near: Point | None, radius_m: int | None) -> list[Place]:
        params: dict[str, Any] = {"q": query, "limit": limit}
        if near is not None:  # a soft bias, not a filter: "pizza" near the user first
            d = (radius_m or 20_000) / 111_320.0
            params["viewbox"] = f"{near.lng - d:.5f},{near.lat + d:.5f},{near.lng + d:.5f},{near.lat - d:.5f}"
        found = [_place(x) for x in await self._nom("search", params)]
        if near is not None:
            for p in found:
                p.distance_m = haversine_m(near, p.point)
            found.sort(key=lambda p: p.distance_m or 0.0)
        return found

    async def _nearby(self, centre: Point, radius_m: int, category: str, limit: int) -> list[Place]:
        key, _, val = category_tag(category).partition("=")
        q = f"[out:json][timeout:20];nwr(around:{int(radius_m)},{centre.lat:.6f},{centre.lng:.6f})[{key}={val}][name];out center {max(limit * 4, 20)};"
        r = await self._request(
            "POST", self.urls.get("overpass") or OVERPASS, data={"data": q}, headers={"User-Agent": USER_AGENT}
        )
        out: list[Place] = []
        for e in r.json().get("elements", []):
            c = e if "lat" in e else e.get("center") or {}
            tags = e.get("tags") or {}
            if "lat" not in c or not tags.get("name"):
                continue
            p = point(c["lat"], c["lon"])
            addr = ", ".join(
                x
                for x in (
                    " ".join(filter(None, [tags.get("addr:housenumber"), tags.get("addr:street")])),
                    tags.get("addr:city"),
                )
                if x
            )
            out.append(
                Place(
                    tags["name"],
                    p,
                    addr,
                    f"{e.get('type', 'node')}/{e['id']}",
                    category.strip().lower(),
                    {
                        "opening_hours": tags.get("opening_hours"),
                        "phone": tags.get("phone") or tags.get("contact:phone"),
                        "website": tags.get("website") or tags.get("contact:website"),
                    },
                    haversine_m(centre, p),
                )
            )
        out.sort(key=lambda p: p.distance_m or 0)
        if not out and _category_word(category) not in CATEGORIES:
            # Guessed as an amenity and nothing came: "none nearby" would be a claim PAI cannot make.
            raise MapsError(
                f"OpenStreetMap has no category {category.strip()[:40]!r} that PAI knows, so nothing can be said about "
                f"what is nearby. Use maps.search_places, or one of: {', '.join(sorted(CATEGORIES))}.",
                failure=ProviderFailure.BAD_REQUEST,
            )
        return out[:limit]

    async def _details(self, place_id: str) -> Place | None:
        m = _OSM_ID.fullmatch(place_id.strip())
        if not m:
            raise MapsError(
                "place id must look like node/123, way/123 or relation/123 (as returned by the place searches).",
                failure=ProviderFailure.BAD_REQUEST,
            )
        data = await self._nom("lookup", {"osm_ids": m.group(1)[0].upper() + m.group(2), "extratags": 1})
        if not data:
            return None
        x = data[0]
        tags = x.get("extratags") or {}
        p = _place(x)
        p.extra = {
            "opening_hours": tags.get("opening_hours"),
            "phone": tags.get("phone") or tags.get("contact:phone"),
            "website": tags.get("website") or tags.get("contact:website"),
            "wheelchair": tags.get("wheelchair"),
            "cuisine": tags.get("cuisine"),
        }
        return p

    async def _route(self, a: Point, b: Point, mode: str, alternatives: bool) -> list[Route]:
        base = (self.urls.get("osrm") or OSRM_PUBLIC[mode]).rstrip("/")
        coords = f"{a.lng:.6f},{a.lat:.6f};{b.lng:.6f},{b.lat:.6f}"
        r = await self._request(
            "GET",
            f"{base}/route/v1/{_PROFILE[mode]}/{coords}",
            params={"overview": "false", "steps": "true", "alternatives": "true" if alternatives else "false"},
            headers={"User-Agent": USER_AGENT},
        )
        d = r.json()
        if d.get("code") == "NoRoute" or not d.get("routes"):
            return []
        if d.get("code") != "Ok":
            code = str(d.get("code"))
            raise MapsError(
                f"The routing service could not plan this trip ({code[:30]}).",
                failure=ProviderFailure.BAD_REQUEST if code in _OSRM_INPUT_CODES else ProviderFailure.BAD_REPLY,
            )
        return [
            Route(
                float(x["distance"]),
                float(x["duration"]),
                [_step(s) for leg in x.get("legs", []) for s in leg.get("steps", [])],
                ", ".join(
                    dict.fromkeys(
                        s.get("name") for leg in x.get("legs", []) for s in leg.get("steps", []) if s.get("name")
                    )
                )[:120],
            )
            for x in d["routes"]
        ]


def _step(s: dict[str, Any]) -> Step:
    m = s.get("maneuver") or {}
    kind, mod, name = str(m.get("type", "")), str(m.get("modifier", "")), str(s.get("name") or "")
    if kind == "depart":
        text = "Head " + (mod or "out")
    elif kind == "arrive":
        text = "Arrive at your destination" + (f" ({mod})" if mod in ("left", "right") else "")
    elif kind in ("roundabout", "rotary"):
        text = f"At the roundabout take exit {m.get('exit')}" if m.get("exit") else "Enter the roundabout"
    elif kind == "merge":
        text = "Merge " + mod
    elif kind in ("continue", "new name"):
        text = "Continue" + (" " + mod if mod and mod != "straight" else "")
    elif kind == "end of road":
        text = "At the end of the road turn " + mod
    elif kind == "fork":
        text = "Keep " + mod
    else:
        text = ("Turn " + mod) if mod else (kind.capitalize() or "Continue")
    if name and kind != "arrive":
        text += f" onto {name}"
    return Step(text.strip(), float(s.get("distance", 0)), float(s.get("duration", 0)))

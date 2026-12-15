"""Google Maps Platform (needs MAPS__GOOGLE_API_KEY with the Geocoding, Places and Directions APIs enabled)."""

from __future__ import annotations

import html
import re
from typing import Any

from pai.common.provider import ProviderFailure
from pai.maps.geo import MapsError, Point, haversine_m, point

from .base import MapsProvider, Place, Route, Step

BASE = "https://maps.googleapis.com/maps/api"
_MODE = {"driving": "driving", "walking": "walking", "cycling": "bicycling"}
_TYPE = {
    "fuel": "gas_station",
    "petrol": "gas_station",
    "grocery": "convenience_store",
    "hotel": "lodging",
    "toilets": "",
    "doctor": "doctor",
    "clinic": "",
    "charging_station": "",
    "bus_stop": "bus_station",
    "train_station": "train_station",
}


#: Google's answer statuses -> failure kind (anything else is a reply we cannot use)
_STATUS_FAILURE = {
    "OVER_QUERY_LIMIT": ProviderFailure.RATE_LIMITED,
    "OVER_DAILY_LIMIT": ProviderFailure.RATE_LIMITED,
    "REQUEST_DENIED": ProviderFailure.AUTH,
    "INVALID_REQUEST": ProviderFailure.BAD_REQUEST,
    "MAX_WAYPOINTS_EXCEEDED": ProviderFailure.BAD_REQUEST,
    "MAX_ROUTE_LENGTH_EXCEEDED": ProviderFailure.BAD_REQUEST,
    "UNKNOWN_ERROR": ProviderFailure.SERVER_ERROR,
}
_PLACE_ID = re.compile(r"[A-Za-z0-9_-]{10,}")


def _loc(r: dict[str, Any]) -> Point:
    g = (r.get("geometry") or {}).get("location") or {}
    return point(g["lat"], g["lng"])


def _status(d: dict[str, Any]) -> bool:
    s = d.get("status")
    if s == "OK":
        return True
    if s == "ZERO_RESULTS":
        return False
    raise MapsError(
        f"Google Maps refused the request ({str(s)[:30]}). Check the API key and that the needed APIs are enabled.",
        failure=_STATUS_FAILURE.get(str(s), ProviderFailure.BAD_REPLY),
    )


def _clean(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", s or "")).replace("  ", " ").strip()


def _place(r: dict[str, Any]) -> Place:
    types = r.get("types") or []
    return Place(
        str(r.get("name") or str(r.get("formatted_address", "")).split(",")[0]),
        _loc(r),
        str(r.get("formatted_address") or r.get("vicinity") or ""),
        str(r.get("place_id", "")),
        str(types[0]) if types else "",
        {
            "rating": r.get("rating"),
            "ratings_count": r.get("user_ratings_total"),
            "open_now": (r.get("opening_hours") or {}).get("open_now"),
        },
    )


class Google(MapsProvider):
    name = "google"
    needs_key = True

    def owns_place_id(self, place_id: str) -> bool:
        return _PLACE_ID.fullmatch(place_id.strip()) is not None

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        r = await self._request(
            "GET", f"{BASE}/{path}/json", params={**params, "key": self.api_key, "language": self.language}
        )
        data: dict[str, Any] = r.json()
        return data

    async def _geocode(self, query: str, limit: int) -> list[Place]:
        d = await self._get("geocode", {"address": query})
        return [_place(x) for x in d.get("results", [])][:limit] if _status(d) else []

    async def _reverse(self, p: Point) -> Place | None:
        d = await self._get("geocode", {"latlng": f"{p.lat},{p.lng}"})
        return _place(d["results"][0]) if _status(d) else None

    async def _search(self, query: str, limit: int, near: Point | None, radius_m: int | None) -> list[Place]:
        params: dict[str, Any] = {"query": query}
        if near is not None:
            params.update(location=f"{near.lat},{near.lng}", radius=radius_m or 20_000)
        d = await self._get("place/textsearch", params)
        found = [_place(x) for x in d.get("results", [])] if _status(d) else []
        if near is not None:
            for p in found:
                p.distance_m = haversine_m(near, p.point)
        return found[:limit]

    async def _nearby(self, centre: Point, radius_m: int, category: str, limit: int) -> list[Place]:
        c = category.strip().lower().replace(" ", "_")
        params: dict[str, Any] = {"location": f"{centre.lat},{centre.lng}", "radius": radius_m}
        t = _TYPE.get(c, c)
        params.update({"type": t} if t else {"keyword": c.replace("_", " ")})
        d = await self._get("place/nearbysearch", params)
        found = [_place(x) for x in d.get("results", [])] if _status(d) else []
        for p in found:
            p.distance_m = haversine_m(centre, p.point)
        found.sort(key=lambda p: p.distance_m or 0)
        return found[:limit]

    async def _details(self, place_id: str) -> Place | None:
        d = await self._get(
            "place/details",
            {
                "place_id": place_id.strip(),
                "fields": "name,formatted_address,geometry,place_id,type,formatted_phone_number,website,opening_hours,rating,user_ratings_total",
            },
        )
        if d.get("status") in ("NOT_FOUND", "INVALID_REQUEST", "ZERO_RESULTS"):
            return None
        _status(d)
        r = d["result"]
        p = _place(r)
        p.extra.update(
            phone=r.get("formatted_phone_number"),
            website=r.get("website"),
            opening_hours="; ".join((r.get("opening_hours") or {}).get("weekday_text") or []),
        )
        return p

    async def _route(self, a: Point, b: Point, mode: str, alternatives: bool) -> list[Route]:
        d = await self._get(
            "directions",
            {
                "origin": f"{a.lat},{a.lng}",
                "destination": f"{b.lat},{b.lng}",
                "mode": _MODE[mode],
                "alternatives": "true" if alternatives else "false",
            },
        )
        if not _status(d):
            return []
        out = []
        for r in d["routes"]:
            out.append(
                Route(
                    float(sum(leg["distance"]["value"] for leg in r["legs"])),
                    float(sum(leg["duration"]["value"] for leg in r["legs"])),
                    [
                        Step(
                            _clean(s.get("html_instructions", "")),
                            float(s["distance"]["value"]),
                            float(s["duration"]["value"]),
                        )
                        for leg in r["legs"]
                        for s in leg.get("steps", [])
                    ],
                    str(r.get("summary", ""))[:120],
                )
            )
        return out

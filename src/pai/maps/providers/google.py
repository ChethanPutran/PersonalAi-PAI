"""Google Maps Platform (needs MAPS__GOOGLE_API_KEY with the Geocoding, Places and Directions APIs enabled)."""
from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Optional

from pai.maps.geo import MapsError, Point, haversine_m, point
from .base import MapsProvider, Place, Route, Step

BASE = "https://maps.googleapis.com/maps/api"
_MODE = {"driving": "driving", "walking": "walking", "cycling": "bicycling"}
_TYPE = {"fuel": "gas_station", "petrol": "gas_station", "grocery": "convenience_store", "hotel": "lodging", "toilets": "",
         "doctor": "doctor", "clinic": "", "charging_station": "", "bus_stop": "bus_station", "train_station": "train_station"}


def _loc(r: Dict[str, Any]) -> Point:
    g = (r.get("geometry") or {}).get("location") or {}
    return point(g["lat"], g["lng"])


def _status(d: Dict[str, Any]) -> bool:
    s = d.get("status")
    if s == "OK":
        return True
    if s == "ZERO_RESULTS":
        return False
    raise MapsError(f"Google Maps refused the request ({str(s)[:30]}). Check the API key and that the needed APIs are enabled.")


def _clean(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", s or "")).replace("  ", " ").strip()


def _place(r: Dict[str, Any]) -> Place:
    types = r.get("types") or []
    return Place(str(r.get("name") or str(r.get("formatted_address", "")).split(",")[0]), _loc(r),
                 str(r.get("formatted_address") or r.get("vicinity") or ""), str(r.get("place_id", "")), str(types[0]) if types else "",
                 {"rating": r.get("rating"), "ratings_count": r.get("user_ratings_total"),
                  "open_now": (r.get("opening_hours") or {}).get("open_now")})


class Google(MapsProvider):
    name = "google"
    needs_key = True

    async def _get(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        r = await self._request("GET", f"{BASE}/{path}/json", params={**params, "key": self.api_key, "language": self.language})
        return r.json()

    async def _geocode(self, query: str, limit: int) -> List[Place]:
        d = await self._get("geocode", {"address": query})
        return [_place(x) for x in d.get("results", [])][:limit] if _status(d) else []

    async def _reverse(self, p: Point) -> Optional[Place]:
        d = await self._get("geocode", {"latlng": f"{p.lat},{p.lng}"})
        return _place(d["results"][0]) if _status(d) else None

    async def _search(self, query: str, limit: int, near: Optional[Point], radius_m: Optional[int]) -> List[Place]:
        params: Dict[str, Any] = {"query": query}
        if near is not None:
            params.update(location=f"{near.lat},{near.lng}", radius=radius_m or 20_000)
        d = await self._get("place/textsearch", params)
        found = [_place(x) for x in d.get("results", [])] if _status(d) else []
        if near is not None:
            for p in found:
                p.distance_m = haversine_m(near, p.point)
        return found[:limit]

    async def _nearby(self, centre: Point, radius_m: int, category: str, limit: int) -> List[Place]:
        c = category.strip().lower().replace(" ", "_")
        params: Dict[str, Any] = {"location": f"{centre.lat},{centre.lng}", "radius": radius_m}
        t = _TYPE.get(c, c)
        params.update({"type": t} if t else {"keyword": c.replace("_", " ")})
        d = await self._get("place/nearbysearch", params)
        found = [_place(x) for x in d.get("results", [])] if _status(d) else []
        for p in found:
            p.distance_m = haversine_m(centre, p.point)
        found.sort(key=lambda p: p.distance_m or 0)
        return found[:limit]

    async def _details(self, place_id: str) -> Optional[Place]:
        d = await self._get("place/details", {"place_id": place_id.strip(), "fields":
                            "name,formatted_address,geometry,place_id,type,formatted_phone_number,website,opening_hours,rating,user_ratings_total"})
        if d.get("status") in ("NOT_FOUND", "INVALID_REQUEST", "ZERO_RESULTS"):
            return None
        _status(d)
        r = d["result"]
        p = _place(r)
        p.extra.update(phone=r.get("formatted_phone_number"), website=r.get("website"),
                       opening_hours="; ".join((r.get("opening_hours") or {}).get("weekday_text") or []))
        return p

    async def _route(self, a: Point, b: Point, mode: str, alternatives: bool) -> List[Route]:
        d = await self._get("directions", {"origin": f"{a.lat},{a.lng}", "destination": f"{b.lat},{b.lng}",
                                           "mode": _MODE[mode], "alternatives": "true" if alternatives else "false"})
        if not _status(d):
            return []
        out = []
        for r in d["routes"]:
            leg = r["legs"][0]
            out.append(Route(float(sum(l["distance"]["value"] for l in r["legs"])), float(sum(l["duration"]["value"] for l in r["legs"])),
                             [Step(_clean(s.get("html_instructions", "")), float(s["distance"]["value"]), float(s["duration"]["value"]))
                              for l in r["legs"] for s in l.get("steps", [])], str(r.get("summary", ""))[:120]))
        return out

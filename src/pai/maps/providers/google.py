"""Google Maps Platform: Geocoding API, Places API (New) and Routes API (key in MAPS__GOOGLE_API_KEY).

Google stopped offering the legacy Places and Directions APIs to new projects, so places go through Places API (New)
(`places.googleapis.com/v1`: text search, nearby search, place details) and routes through the Routes API
(`routes.googleapis.com/directions/v2:computeRoutes`). Geocoding keeps the Geocoding API, which is current.

Both new APIs bill by the fields asked for (a required field mask): searches ask only for the basic place fields; details
also ask for phone, website, opening hours and rating, which `maps.get_place_details` promises. The key goes in the
``X-Goog-Api-Key`` header for the new APIs (never in a URL that a trace could record).
"""

from __future__ import annotations

import html
import re
from typing import Any

import httpx

from pai.common.provider import ProviderError, ProviderFailure
from pai.maps.geo import MapsError, Point, haversine_m, point

from .base import MapsProvider, Place, Route, Step

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
PLACES_URL = "https://places.googleapis.com/v1/places"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

#: Places API (New) limits
MAX_PAGE_SIZE = 20
MAX_RADIUS_M = 50_000.0

#: what a search returns (the cheaper "Pro" fields: no rating / hours / contact)
_SEARCH_FIELDS = "places.id,places.displayName,places.formattedAddress,places.location,places.types,places.primaryType"
#: what details return (no ``places.`` prefix on a single place)
_DETAILS_FIELDS = (
    "id,displayName,formattedAddress,location,types,primaryType,nationalPhoneNumber,websiteUri,"
    "regularOpeningHours.weekdayDescriptions,rating,userRatingCount"
)
_ROUTE_FIELDS = (
    "routes.distanceMeters,routes.duration,routes.description,"
    "routes.legs.steps.distanceMeters,routes.legs.steps.staticDuration,routes.legs.steps.navigationInstruction"
)

_TRAVEL_MODE = {"driving": "DRIVE", "walking": "WALK", "cycling": "BICYCLE"}

#: PAI category -> Places (New) type. Only listed types go to Nearby Search (an unknown type is a 400 there); any other
#: category is searched as text near the centre.
_NEARBY_TYPE = {
    "fuel": "gas_station",
    "petrol": "gas_station",
    "gas_station": "gas_station",
    "grocery": "grocery_store",
    "grocery_store": "grocery_store",
    "supermarket": "supermarket",
    "convenience_store": "convenience_store",
    "hotel": "lodging",
    "lodging": "lodging",
    "charging_station": "electric_vehicle_charging_station",
    "bus_stop": "bus_station",
    "bus_station": "bus_station",
    "train_station": "train_station",
    "subway_station": "subway_station",
    "airport": "airport",
    "restaurant": "restaurant",
    "cafe": "cafe",
    "bar": "bar",
    "bakery": "bakery",
    "pharmacy": "pharmacy",
    "hospital": "hospital",
    "doctor": "doctor",
    "dentist": "dentist",
    "atm": "atm",
    "bank": "bank",
    "parking": "parking",
    "gym": "gym",
    "park": "park",
    "library": "library",
    "post_office": "post_office",
    "police": "police",
    "school": "school",
    "shopping_mall": "shopping_mall",
    "museum": "museum",
    "movie_theater": "movie_theater",
    "tourist_attraction": "tourist_attraction",
    "car_repair": "car_repair",
    "car_wash": "car_wash",
}

#: Geocoding API answer statuses -> failure kind (anything else is a reply we cannot use)
_STATUS_FAILURE = {
    "OVER_QUERY_LIMIT": ProviderFailure.RATE_LIMITED,
    "OVER_DAILY_LIMIT": ProviderFailure.RATE_LIMITED,
    "REQUEST_DENIED": ProviderFailure.AUTH,
    "INVALID_REQUEST": ProviderFailure.BAD_REQUEST,
    "UNKNOWN_ERROR": ProviderFailure.SERVER_ERROR,
}
#: google.rpc error status / reason (Places New, Routes) -> failure kind. A bad key is HTTP 400 there, not 401.
_RPC_FAILURE = {
    "API_KEY_INVALID": ProviderFailure.AUTH,
    "API_KEY_SERVICE_BLOCKED": ProviderFailure.AUTH,
    "SERVICE_DISABLED": ProviderFailure.AUTH,
    "PERMISSION_DENIED": ProviderFailure.AUTH,
    "UNAUTHENTICATED": ProviderFailure.AUTH,
    "RESOURCE_EXHAUSTED": ProviderFailure.RATE_LIMITED,
    "RATE_LIMIT_EXCEEDED": ProviderFailure.RATE_LIMITED,
}
#: which Cloud API a host is, for the admin's hint
_API_NAME = {
    "maps.googleapis.com": "Geocoding API",
    "places.googleapis.com": "Places API (New)",
    "routes.googleapis.com": "Routes API",
}
_PLACE_ID = re.compile(r"[A-Za-z0-9_-]{10,}")
_HTTP_NOT_FOUND = 404


class _PlaceNotFoundError(MapsError):
    """Places (New) answered 404 for a place id: details report "not found", never an outage."""


def _rpc_reason(resp: httpx.Response) -> str:
    """The most specific google.rpc code in an error body (a ``details[].reason`` before the ``status``), or ''."""
    try:
        err = resp.json().get("error") or {}
    except ValueError:
        return ""
    for d in err.get("details") or []:
        if isinstance(d, dict) and d.get("reason"):
            return str(d["reason"])
    return str(err.get("status") or "")


def _geocode_status(d: dict[str, Any]) -> bool:
    s = d.get("status")
    if s == "OK":
        return True
    if s == "ZERO_RESULTS":
        return False
    raise MapsError(
        f"Google Maps refused the request ({str(s)[:30]}). Check the API key and that the Geocoding API is enabled.",
        failure=_STATUS_FAILURE.get(str(s), ProviderFailure.BAD_REPLY),
    )


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _seconds(value: Any) -> float:
    """A google.protobuf.Duration as JSON ("1234s", "12.5s") in seconds."""
    text = str(value or "0s")
    return float(text[:-1] if text.endswith("s") else text)


def _geocoded(r: dict[str, Any]) -> Place:
    g = (r.get("geometry") or {}).get("location") or {}
    types = r.get("types") or []
    return Place(
        str(r.get("formatted_address", "")).split(",")[0],
        point(g["lat"], g["lng"]),
        str(r.get("formatted_address") or ""),
        str(r.get("place_id", "")),
        str(types[0]) if types else "",
    )


def _place(r: dict[str, Any]) -> Place:
    loc = r.get("location") or {}
    types = r.get("types") or []
    address = str(r.get("formattedAddress") or "")
    return Place(
        str((r.get("displayName") or {}).get("text") or address.split(",")[0]),
        point(loc["latitude"], loc["longitude"]),
        address,
        str(r.get("id", "")),
        str(r.get("primaryType") or (types[0] if types else "")),
    )


def _circle(centre: Point, radius_m: float) -> dict[str, Any]:
    return {
        "circle": {
            "center": {"latitude": centre.lat, "longitude": centre.lng},
            "radius": min(float(radius_m), MAX_RADIUS_M),
        }
    }


class Google(MapsProvider):
    name = "google"
    needs_key = True

    def owns_place_id(self, place_id: str) -> bool:
        return _PLACE_ID.fullmatch(place_id.strip()) is not None

    def http_error(self, exc: httpx.HTTPError) -> ProviderError:
        """Google's own error codes first: a refused key is HTTP 400 on the new APIs, which must not read as bad input."""
        if not isinstance(exc, httpx.HTTPStatusError):
            return super().http_error(exc)
        resp = exc.response
        api = _API_NAME.get(resp.request.url.host, "Google Maps")
        if resp.status_code == _HTTP_NOT_FOUND and resp.request.url.host == "places.googleapis.com":
            return _PlaceNotFoundError("That place was not found.")
        reason = _rpc_reason(resp)
        failure = _RPC_FAILURE.get(reason)
        if failure is ProviderFailure.AUTH:
            return MapsError(
                f"Google Maps refused the request ({reason[:40]}). Check the API key, its API restrictions and that "
                f"the {api} is enabled.",
                failure=failure,
            )
        if failure is not None:
            return MapsError(f"Google Maps {api} quota or rate limit reached ({reason[:40]}).", failure=failure)
        return super().http_error(exc)

    def _headers(self, fields: str) -> dict[str, str]:
        return {"X-Goog-Api-Key": str(self.api_key), "X-Goog-FieldMask": fields}

    async def _post(self, url: str, body: dict[str, Any], fields: str) -> dict[str, Any]:
        r = await self._request("POST", url, json=body, headers=self._headers(fields))
        data: dict[str, Any] = r.json()
        return data

    async def _geocode_call(self, params: dict[str, Any]) -> dict[str, Any]:
        r = await self._request("GET", GEOCODE_URL, params={**params, "key": self.api_key, "language": self.language})
        data: dict[str, Any] = r.json()
        return data

    async def _geocode(self, query: str, limit: int) -> list[Place]:
        d = await self._geocode_call({"address": query})
        return [_geocoded(x) for x in d.get("results", [])][:limit] if _geocode_status(d) else []

    async def _reverse(self, p: Point) -> Place | None:
        d = await self._geocode_call({"latlng": f"{p.lat},{p.lng}"})
        return _geocoded(d["results"][0]) if _geocode_status(d) else None

    async def _text_search(self, query: str, limit: int, near: Point | None, radius_m: float) -> list[Place]:
        body: dict[str, Any] = {
            "textQuery": query,
            "pageSize": max(1, min(limit, MAX_PAGE_SIZE)),
            "languageCode": self.language,
        }
        if near is not None:
            body["locationBias"] = _circle(near, radius_m)
        d = await self._post(f"{PLACES_URL}:searchText", body, _SEARCH_FIELDS)
        return [_place(x) for x in d.get("places") or []]

    async def _search(self, query: str, limit: int, near: Point | None, radius_m: int | None) -> list[Place]:
        found = await self._text_search(query, limit, near, radius_m or 20_000)
        if near is not None:
            for p in found:
                p.distance_m = haversine_m(near, p.point)
        return found[:limit]

    async def _nearby(self, centre: Point, radius_m: int, category: str, limit: int) -> list[Place]:
        c = category.strip().lower().replace(" ", "_")
        place_type = _NEARBY_TYPE.get(c)
        if place_type is not None:
            body = {
                "includedTypes": [place_type],
                "maxResultCount": max(1, min(limit, MAX_PAGE_SIZE)),
                "rankPreference": "DISTANCE",
                "locationRestriction": _circle(centre, radius_m),
                "languageCode": self.language,
            }
            d = await self._post(f"{PLACES_URL}:searchNearby", body, _SEARCH_FIELDS)
            found = [_place(x) for x in d.get("places") or []]
        else:
            # Nearby Search (New) takes types only, no keyword: other categories are a text search biased to the
            # circle, then cut to it (a bias may return places outside).
            found = await self._text_search(c.replace("_", " "), MAX_PAGE_SIZE, centre, radius_m)
        for p in found:
            p.distance_m = haversine_m(centre, p.point)
        found = [p for p in found if (p.distance_m or 0) <= radius_m]
        found.sort(key=lambda p: p.distance_m or 0)
        return found[:limit]

    async def _details(self, place_id: str) -> Place | None:
        pid = place_id.strip()
        if not self.owns_place_id(pid):
            return None
        try:
            r = await self._request(
                "GET",
                f"{PLACES_URL}/{pid}",
                params={"languageCode": self.language},
                headers=self._headers(_DETAILS_FIELDS),
            )
        except _PlaceNotFoundError:
            return None
        except MapsError as err:
            if err.failure is ProviderFailure.BAD_REQUEST:  # an id Google cannot parse: not found, as before
                return None
            raise
        d: dict[str, Any] = r.json()
        p = _place(d)
        p.extra.update(
            phone=d.get("nationalPhoneNumber"),
            website=d.get("websiteUri"),
            opening_hours="; ".join((d.get("regularOpeningHours") or {}).get("weekdayDescriptions") or []),
            rating=d.get("rating"),
            ratings_count=d.get("userRatingCount"),
        )
        return p

    async def _route(self, a: Point, b: Point, mode: str, alternatives: bool) -> list[Route]:
        body = {
            "origin": {"location": {"latLng": {"latitude": a.lat, "longitude": a.lng}}},
            "destination": {"location": {"latLng": {"latitude": b.lat, "longitude": b.lng}}},
            "travelMode": _TRAVEL_MODE[mode],
            "computeAlternativeRoutes": alternatives,
            "languageCode": self.language,
            "units": "METRIC",
        }
        d = await self._post(ROUTES_URL, body, _ROUTE_FIELDS)
        out = []
        for r in d.get("routes") or []:
            steps = [s for leg in r.get("legs") or [] for s in leg.get("steps") or []]
            out.append(
                Route(
                    float(r.get("distanceMeters") or 0),
                    _seconds(r.get("duration")),
                    [
                        Step(
                            _clean((s.get("navigationInstruction") or {}).get("instructions", "")),
                            float(s.get("distanceMeters") or 0),
                            _seconds(s.get("staticDuration")),
                        )
                        for s in steps
                    ],
                    str(r.get("description", ""))[:120],
                )
            )
        return out

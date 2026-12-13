"""Pure geography: coordinate checks, distances, links. No network, no provider."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from pai.common.provider import ProviderError

EARTH_RADIUS_M = 6_371_008.8
MODES = ("driving", "walking", "cycling")
# typical straight-line-to-road speeds, used ONLY by ``calculate_distance`` when no routing is wanted (km/h)
_FALLBACK_KMH = {"driving": 40.0, "walking": 5.0, "cycling": 15.0}


class MapsError(ProviderError):
    """A maps request could not be answered. The message is safe to show the user."""


@dataclass(frozen=True)
class Point:
    lat: float
    lng: float

    def as_dict(self) -> dict[str, float]:
        return {"lat": round(self.lat, 6), "lng": round(self.lng, 6)}


_MAX_LAT_DEG = 90
_MAX_LNG_DEG = 180
_METERS_PER_KM = 1000


def point(lat: Any, lng: Any) -> Point:
    try:
        la, ln = float(lat), float(lng)
    except (TypeError, ValueError):
        raise MapsError("Coordinates must be numbers (lat, lng).") from None
    if (
        not (math.isfinite(la) and math.isfinite(ln))
        or not -_MAX_LAT_DEG <= la <= _MAX_LAT_DEG
        or not -_MAX_LNG_DEG <= ln <= _MAX_LNG_DEG
    ):
        raise MapsError("Coordinates are out of range: lat must be -90..90 and lng -180..180.")
    return Point(la, ln)


def parse_point(value: Any) -> Point | None:
    """A ``{lat, lng}`` object (or ``lon``/``latitude``/``longitude``), or ``None`` when it is not one."""
    if not isinstance(value, dict):
        return None
    la = value.get("lat", value.get("latitude"))
    ln = value.get("lng", value.get("lon", value.get("longitude")))
    if la is None or ln is None:
        return None
    return point(la, ln)


def haversine_m(a: Point, b: Point) -> float:
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lng - a.lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a: Point, b: Point) -> float:
    p1, p2, dl = math.radians(a.lat), math.radians(b.lat), math.radians(b.lng - a.lng)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass(deg: float) -> str:
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int((deg + 22.5) // 45) % 8]


def fallback_duration_s(distance_m: float, mode: str) -> float:
    return distance_m / 1000 / _FALLBACK_KMH[mode] * 3600


def check_mode(mode: Any) -> str:
    m = str(mode or "driving").strip().lower()
    m = {
        "car": "driving",
        "drive": "driving",
        "walk": "walking",
        "foot": "walking",
        "bike": "cycling",
        "bicycle": "cycling",
    }.get(m, m)
    if m not in MODES:
        raise MapsError(f"mode must be one of {', '.join(MODES)}.")
    return m


def human_duration(seconds: float) -> str:
    s = max(0, round(seconds))
    h, m = divmod(s // 60, 60)
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{m} min" if m else f"{s} s"


def human_distance(meters: float) -> str:
    return f"{meters:.0f} m" if meters < _METERS_PER_KM else f"{meters / _METERS_PER_KM:.1f} km"


def map_link(p: Point, zoom: int = 15) -> str:
    return f"https://www.openstreetmap.org/?mlat={p.lat:.6f}&mlon={p.lng:.6f}#map={zoom}/{p.lat:.5f}/{p.lng:.5f}"


def directions_link(a: Point, b: Point, mode: str) -> str:
    engine = {"driving": "fossgis_osrm_car", "walking": "fossgis_osrm_foot", "cycling": "fossgis_osrm_bike"}[mode]
    return (
        f"https://www.openstreetmap.org/directions?engine={engine}"
        f"&route={quote(f'{a.lat:.6f},{a.lng:.6f};{b.lat:.6f},{b.lng:.6f}', safe=',;')}"
    )

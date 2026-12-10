"""``maps:`` settings (pai.maps). The Google key is NOT here: it lives in .env (MAPS__GOOGLE_API_KEY)."""
from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, Field


class MapsProviderName(StrEnum):
    OSM = "osm"          # Nominatim + Overpass + OSRM, no key
    GOOGLE = "google"    # MAPS__GOOGLE_API_KEY


class MapsConfig(BaseModel):
    # Which provider answers every maps.* capability. Switch it in Settings; it applies to the running server (reload).
    provider: MapsProviderName = MapsProviderName.OSM
    max_results: int = Field(default=5, ge=1, le=20)
    max_radius_m: int = Field(default=10_000, ge=100, le=50_000)       # largest "nearby" radius a request may ask for
    timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    language: str = Field(default="en", min_length=2, max_length=10)
    # Self-hosted services for the osm provider (null = the public ones, rate limited and for light use only)
    nominatim_url: Optional[str] = None
    overpass_url: Optional[str] = None
    osrm_url: Optional[str] = None

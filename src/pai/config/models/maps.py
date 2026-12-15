"""``maps:`` settings (pai.maps). The Google key is NOT here: it lives in .env (MAPS__GOOGLE_API_KEY)."""

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from .provider_order import (
    DEFAULT_COOLDOWN_SECONDS,
    MAX_COOLDOWN_SECONDS,
    MIN_COOLDOWN_SECONDS,
    check_auto_order,
    order_field_schema,
    provider_field_schema,
)


class MapsProviderName(StrEnum):
    OSM = "osm"  # Nominatim + Overpass + OSRM, no key
    GOOGLE = "google"  # MAPS__GOOGLE_API_KEY
    AUTO = "auto"  # try auto_order, failing over to the next ready provider (PAI-BIP-010)


#: the real providers (every member but AUTO)
MAPS_PROVIDERS: tuple[MapsProviderName, ...] = tuple(p for p in MapsProviderName if p is not MapsProviderName.AUTO)
#: ``auto`` with no auto_order: free providers only, never a paid one the admin did not list
MAPS_FREE_ORDER: tuple[MapsProviderName, ...] = (MapsProviderName.OSM,)


class MapsConfig(BaseModel):
    # Which provider answers every maps.* capability (auto = auto_order with failover). Switch it in Settings; it applies to
    # the running server (reload).
    provider: MapsProviderName = Field(default=MapsProviderName.OSM, json_schema_extra=provider_field_schema("maps"))
    # Only with provider: auto. Tried in this order; only READY providers are used. Unset = free providers only (osm).
    auto_order: list[MapsProviderName] | None = Field(
        default=None, json_schema_extra=order_field_schema("maps", [p.value for p in MAPS_PROVIDERS])
    )
    # How long a provider that keeps failing (or answered 429 / refused the key) is skipped in auto mode.
    auto_cooldown_seconds: float = Field(
        default=DEFAULT_COOLDOWN_SECONDS, ge=MIN_COOLDOWN_SECONDS, le=MAX_COOLDOWN_SECONDS
    )
    max_results: int = Field(default=5, ge=1, le=20)
    max_radius_m: int = Field(default=10_000, ge=100, le=50_000)  # largest "nearby" radius a request may ask for
    timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    language: str = Field(default="en", min_length=2, max_length=10)
    # Self-hosted services for the osm provider (null = the public ones, rate limited and for light use only)
    nominatim_url: str | None = None
    overpass_url: str | None = None
    osrm_url: str | None = None

    _check_order = field_validator("auto_order")(check_auto_order)

    def effective_auto_order(self) -> list[str]:
        """The providers ``auto`` tries, in order: ``auto_order``, else the free default."""
        return [p.value for p in (self.auto_order or MAPS_FREE_ORDER)]

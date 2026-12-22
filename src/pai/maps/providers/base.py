"""Provider contract for the maps plugin: shared place/route/step types and the HTTP-backed provider base class."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from pai.common.provider import ServiceProvider
from pai.maps.geo import MapsError, Point
from pai_providers import ProviderFailure
from pai_trace.outbound import host_of
from pai_trace.tracer import get_tracer


@dataclass
class Place:
    name: str
    point: Point
    address: str = ""
    id: str = ""  # provider's own id, accepted back by ``details``
    category: str = ""
    extra: dict[str, Any] = field(default_factory=dict)  # rating, opening_hours, phone, website ...
    distance_m: float | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name[:200], "address": self.address[:300], **self.point.as_dict()}
        if self.id:
            out["id"] = self.id
        if self.category:
            out["category"] = self.category
        if self.distance_m is not None:
            out["distance_m"] = round(self.distance_m)
        for k, v in self.extra.items():
            if v not in (None, "", []):
                out[k] = v[:300] if isinstance(v, str) else v
        return out


@dataclass
class Step:
    instruction: str
    distance_m: float
    duration_s: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "instruction": self.instruction[:200],
            "distance_m": round(self.distance_m),
            "duration_s": round(self.duration_s),
        }


@dataclass
class Route:
    distance_m: float
    duration_s: float
    steps: list[Step] = field(default_factory=list)
    summary: str = ""


class MapsProvider(ServiceProvider):
    """One place that talks to one map service. Subclasses fill the five coroutines they support (``caps``)."""

    name = ""
    needs_key = False
    kind = "maps"
    family = "maps"
    env_group = "MAPS"
    error_class = MapsError
    caps: frozenset[str] = frozenset({"geocode", "reverse", "search", "nearby", "details", "route"})

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout: float = 10.0,
        urls: dict[str, str] | None = None,
        language: str = "en",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key, self.timeout, self.urls, self.language, self._client = (
            api_key,
            timeout,
            urls or {},
            language,
            client,
        )

    async def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        try:
            async with get_tracer().span("maps.request", provider=self.name, method=method, host=host_of(url)) as span:
                if self._client is not None:
                    resp = await self._client.request(method, url, timeout=self.timeout, **kw)
                else:
                    async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as c:
                        resp = await c.request(method, url, **kw)
                span.set_attribute("status_code", resp.status_code)
                resp.raise_for_status()
                return resp
        except httpx.HTTPError as exc:
            raise self.http_error(exc) from None

    def operations(self) -> frozenset[str]:
        return self.caps

    def owns_place_id(self, place_id: str) -> bool:
        """True when ``place_id`` (without a provider prefix) looks like one of this provider's ids."""
        return False

    async def call(self, op: str, *a: Any, **kw: Any) -> Any:
        async with get_tracer().span("maps.call", provider=self.name, operation=op):
            return await self._call(op, *a, **kw)

    async def _call(self, op: str, *a: Any, **kw: Any) -> Any:
        self.check()
        if op not in self.caps:
            raise MapsError(f"The '{self.name}' maps provider cannot do '{op}'.", failure=ProviderFailure.UNSUPPORTED)
        try:
            return await getattr(self, f"_{op}")(*a, **kw)
        except MapsError:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            raise MapsError(
                f"The '{self.name}' maps provider returned a reply that could not be read.",
                failure=ProviderFailure.BAD_REPLY,
            ) from None

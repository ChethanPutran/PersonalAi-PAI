from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from pai.observability.tracer import get_tracer
from pai.observability.outbound import host_of

from pai.maps.geo import MapsError, Point


@dataclass
class Place:
    name: str
    point: Point
    address: str = ""
    id: str = ""                    # provider's own id, accepted back by ``details``
    category: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)      # rating, opening_hours, phone, website ...
    distance_m: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": self.name[:200], "address": self.address[:300], **self.point.as_dict()}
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

    def as_dict(self) -> Dict[str, Any]:
        return {"instruction": self.instruction[:200], "distance_m": round(self.distance_m), "duration_s": round(self.duration_s)}


@dataclass
class Route:
    distance_m: float
    duration_s: float
    steps: List[Step] = field(default_factory=list)
    summary: str = ""


class MapsProvider:
    """One place that talks to one map service. Subclasses fill the five coroutines they support (``caps``)."""
    name = ""
    needs_key = False
    caps: frozenset = frozenset({"geocode", "reverse", "search", "nearby", "details", "route"})

    def __init__(self, *, api_key: Optional[str] = None, timeout: float = 10.0, urls: Optional[Dict[str, str]] = None,
                 language: str = "en", client: Optional[httpx.AsyncClient] = None) -> None:
        self.api_key, self.timeout, self.urls, self.language, self._client = api_key, timeout, urls or {}, language, client

    def check(self) -> None:
        if self.needs_key and not self.api_key:
            raise MapsError(f"The '{self.name}' maps provider has no API key. Set it in .env "
                            f"(MAPS__{self.name.upper()}_API_KEY) or pick another provider in Settings.")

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
        except httpx.HTTPStatusError as exc:
            raise MapsError(f"The '{self.name}' maps provider answered HTTP {exc.response.status_code}.") from None
        except httpx.HTTPError as exc:
            raise MapsError(f"The '{self.name}' maps provider could not be reached ({type(exc).__name__}).") from None

    async def call(self, op: str, *a: Any, **kw: Any) -> Any:
        async with get_tracer().span("maps.call", provider=self.name, operation=op):
            return await self._call(op, *a, **kw)

    async def _call(self, op: str, *a: Any, **kw: Any) -> Any:
        self.check()
        if op not in self.caps:
            raise MapsError(f"The '{self.name}' maps provider cannot do '{op}'.")
        try:
            return await getattr(self, f"_{op}")(*a, **kw)
        except MapsError:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            raise MapsError(f"The '{self.name}' maps provider returned a reply that could not be read.") from None

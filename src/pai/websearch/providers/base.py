from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from pai.common.provider import ProviderError, ServiceProvider
from pai.observability.tracer import get_tracer
from pai.observability.outbound import host_of

KINDS = ("web", "news", "images", "videos", "places")


class SearchError(ProviderError):
    """A provider could not answer (missing key, HTTP error, bad reply). The message is safe to show the user."""


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)      # kind specific: thumbnail, source, published, address, rating, lat, lng ...

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"title": self.title[:300], "url": self.url, "snippet": self.snippet[:600]}
        for k, v in self.extra.items():
            if v not in (None, "", []):
                out[k] = v[:300] if isinstance(v, str) else v
        return out


class SearchProvider(ServiceProvider):
    name = ""
    needs_key = False
    kind = "search"
    env_group = "WEB_SEARCH"
    error_class = SearchError
    kinds: frozenset = frozenset({"web"})          # what this provider can search; a subclass lists more

    def __init__(self, *, api_key: Optional[str] = None, timeout: float = 10.0, safe_search: bool = True,
                 base_url: Optional[str] = None, client: Optional[httpx.AsyncClient] = None) -> None:
        self.api_key = api_key
        self.timeout = timeout
        self.safe_search = safe_search
        self.base_url = base_url
        self._client = client

    async def search(self, query: str, limit: int, kind: str = "web") -> List[SearchResult]:
        async with get_tracer().span("web_search.search", provider=self.name, kind=kind, limit=limit) as span:
            results = await self._search(query, limit, kind)
            span.set_attribute("result_count", len(results))
            return results

    async def _search(self, query: str, limit: int, kind: str) -> List[SearchResult]:
        self.check()
        if kind not in self.kinds:
            raise SearchError(f"The '{self.name}' provider cannot search {kind}.")
        try:
            return (await getattr(self, f"_{kind}")(query, limit))[:limit]
        except SearchError:
            raise
        except httpx.HTTPError as exc:
            raise SearchError(self.describe_http_error(exc)) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SearchError(f"The '{self.name}' provider returned a reply that could not be read.") from None

    async def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        # host only: the URL carries the query and sometimes the key
        async with get_tracer().span("web_search.request", provider=self.name, method=method, host=host_of(url)) as span:
            if self._client is not None:
                resp = await self._client.request(method, url, timeout=self.timeout, **kw)
            else:
                async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as c:
                    resp = await c.request(method, url, **kw)
            span.set_attribute("status_code", resp.status_code)
            resp.raise_for_status()
            return resp

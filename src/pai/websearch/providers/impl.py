"""The eight providers. Each maps its own reply to ``SearchResult``; nothing else leaves this file."""

from __future__ import annotations

import html
import re
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, urlparse

from pai.common.provider import ProviderFailure

from .base import SearchError, SearchProvider, SearchResult

R = SearchResult


def _g(d: Any, *path: str) -> Any:
    for k in path:
        d = d.get(k) if isinstance(d, dict) else None
    return d


class DuckDuckGo(SearchProvider):
    name = "duckduckgo"
    _LINK = re.compile(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
    _SNIP = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.S)

    @staticmethod
    def _clean(s: str) -> str:
        return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        r = await self._request(
            "POST",
            "https://html.duckduckgo.com/html/",
            data={"q": query, "kp": "1" if self.safe_search else "-2"},
            headers={"User-Agent": "Mozilla/5.0 (compatible; PAI)"},
        )
        links, snips = self._LINK.findall(r.text), self._SNIP.findall(r.text)
        out: list[SearchResult] = []
        for i, (href, title) in enumerate(links):
            if "uddg=" in href:  # DuckDuckGo wraps the target in a redirect
                href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
            if href.startswith("//"):
                href = "https:" + href
            if href.startswith("http"):
                out.append(SearchResult(self._clean(title), href, self._clean(snips[i]) if i < len(snips) else ""))
        return out


class SearXNG(SearchProvider):
    name = "searxng"
    kinds = frozenset({"web", "news", "images", "videos", "places"})
    _CATEGORY: ClassVar[dict[str, str]] = {
        "web": "general",
        "news": "news",
        "images": "images",
        "videos": "videos",
        "places": "map",
    }

    required_urls = frozenset({"searxng_url"})

    def url_settings(self) -> dict[str, str | None]:
        return {"searxng_url": self.base_url}

    def check(self) -> None:
        if not self.base_url:
            raise SearchError(
                "The 'searxng' provider needs web_search.searxng_url (your SearXNG address) in Settings.",
                failure=ProviderFailure.NOT_CONFIGURED,
            )

    async def _kind(self, kind: str, query: str) -> list[dict[str, Any]]:
        r = await self._request(
            "GET",
            (self.base_url or "").rstrip("/") + "/search",
            params={
                "q": query,
                "format": "json",
                "categories": self._CATEGORY[kind],
                "safesearch": 1 if self.safe_search else 0,
            },
        )
        return [x for x in r.json().get("results", []) if x.get("url")]

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        return [R(x.get("title", ""), x["url"], x.get("content", "")) for x in await self._kind("web", query)]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                x.get("content", ""),
                {"published": x.get("publishedDate"), "thumbnail": x.get("thumbnail")},
            )
            for x in await self._kind("news", query)
        ]

    async def _images(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                x.get("content", ""),
                {"image_url": x.get("img_src"), "thumbnail": x.get("thumbnail_src") or x.get("thumbnail")},
            )
            for x in await self._kind("images", query)
        ]

    async def _videos(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                x.get("content", ""),
                {"thumbnail": x.get("thumbnail"), "published": x.get("publishedDate"), "length": x.get("length")},
            )
            for x in await self._kind("videos", query)
        ]

    async def _places(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                x.get("content", ""),
                {"lat": x.get("latitude"), "lng": x.get("longitude"), "address": x.get("address")},
            )
            for x in await self._kind("places", query)
        ]


class Brave(SearchProvider):
    name, needs_key = "brave", True
    kinds = frozenset({"web", "news", "images", "videos"})
    _BASE = "https://api.search.brave.com/res/v1/"

    async def _get(self, path: str, query: str, limit: int) -> list[dict[str, Any]]:
        r = await self._request(
            "GET",
            self._BASE + path,
            params={"q": query, "count": limit, "safesearch": "moderate" if self.safe_search else "off"},
            headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
        )
        return [x for x in r.json().get("results", []) if x.get("url")]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                x.get("description", ""),
                {
                    "source": _g(x, "meta_url", "hostname"),
                    "published": x.get("age"),
                    "thumbnail": _g(x, "thumbnail", "src"),
                },
            )
            for x in await self._get("news/search", query, limit)
        ]

    async def _images(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                "",
                {
                    "image_url": _g(x, "properties", "url"),
                    "thumbnail": _g(x, "thumbnail", "src"),
                    "source": x.get("source"),
                },
            )
            for x in await self._get("images/search", query, limit)
        ]

    async def _videos(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["url"],
                x.get("description", ""),
                {
                    "thumbnail": _g(x, "thumbnail", "src"),
                    "published": x.get("age"),
                    "duration": _g(x, "video", "duration"),
                },
            )
            for x in await self._get("videos/search", query, limit)
        ]

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        r = await self._request(
            "GET",
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": limit, "safesearch": "moderate" if self.safe_search else "off"},
            headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
        )
        return [
            SearchResult(x.get("title", ""), x["url"], x.get("description", ""))
            for x in r.json().get("web", {}).get("results", [])
            if x.get("url")
        ]


class Tavily(SearchProvider):
    name, needs_key = "tavily", True
    kinds = frozenset({"web", "news", "images"})

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        r = await self._request(
            "POST", "https://api.tavily.com/search", json=body, headers={"Authorization": f"Bearer {self.api_key}"}
        )
        data: dict[str, Any] = r.json()
        return data

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(x.get("title", ""), x["url"], x.get("content", ""))
            for x in (await self._post({"query": query, "max_results": limit})).get("results", [])
            if x.get("url")
        ]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        data = await self._post({"query": query, "max_results": limit, "topic": "news"})
        return [
            R(x.get("title", ""), x["url"], x.get("content", ""), {"published": x.get("published_date")})
            for x in data.get("results", [])
            if x.get("url")
        ]

    async def _images(self, query: str, limit: int) -> list[SearchResult]:
        data = await self._post({"query": query, "max_results": 1, "include_images": True})
        return [
            R("", u, "", {"image_url": u})
            if isinstance(u, str)
            else R(u.get("description", ""), u["url"], "", {"image_url": u["url"]})
            for u in data.get("images", [])
        ]


class Serper(SearchProvider):
    name, needs_key = "serper", True
    kinds = frozenset({"web", "news", "images", "videos", "places"})

    async def _post(self, path: str, query: str, limit: int, key: str) -> list[dict[str, Any]]:
        r = await self._request(
            "POST",
            "https://google.serper.dev/" + path,
            json={"q": query, "num": limit},
            headers={"X-API-KEY": self.api_key},
        )
        found: list[dict[str, Any]] = r.json().get(key, [])
        return found

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(x.get("title", ""), x["link"], x.get("snippet", ""))
            for x in await self._post("search", query, limit, "organic")
            if x.get("link")
        ]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["link"],
                x.get("snippet", ""),
                {"source": x.get("source"), "published": x.get("date"), "thumbnail": x.get("imageUrl")},
            )
            for x in await self._post("news", query, limit, "news")
            if x.get("link")
        ]

    async def _images(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x.get("link") or x["imageUrl"],
                "",
                {"image_url": x.get("imageUrl"), "thumbnail": x.get("thumbnailUrl"), "source": x.get("source")},
            )
            for x in await self._post("images", query, limit, "images")
            if x.get("imageUrl")
        ]

    async def _videos(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["link"],
                x.get("snippet", ""),
                {"source": x.get("channel"), "duration": x.get("duration"), "published": x.get("date")},
            )
            for x in await self._post("videos", query, limit, "videos")
            if x.get("link")
        ]

    async def _places(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x.get("website") or "",
                x.get("category", ""),
                {
                    "address": x.get("address"),
                    "lat": x.get("latitude"),
                    "lng": x.get("longitude"),
                    "rating": x.get("rating"),
                    "phone": x.get("phoneNumber"),
                },
            )
            for x in await self._post("places", query, limit, "places")
        ]


class SerpApi(SearchProvider):
    name, needs_key = "serpapi", True
    kinds = frozenset({"web", "news", "images", "videos", "places"})

    async def _get(self, key: str, query: str, limit: int, **extra: Any) -> list[dict[str, Any]]:
        params = {
            "q": query,
            "num": limit,
            "api_key": self.api_key,
            "engine": "google",
            "safe": "active" if self.safe_search else "off",
            **extra,
        }
        found: list[dict[str, Any]] = (
            (await self._request("GET", "https://serpapi.com/search.json", params=params)).json().get(key, [])
        )
        return found

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(x.get("title", ""), x["link"], x.get("snippet", ""))
            for x in await self._get("organic_results", query, limit)
            if x.get("link")
        ]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["link"],
                x.get("snippet", ""),
                {
                    "source": _g(x, "source", "name") or x.get("source"),
                    "published": x.get("date"),
                    "thumbnail": x.get("thumbnail"),
                },
            )
            for x in await self._get("news_results", query, limit, tbm="nws")
            if x.get("link")
        ]

    async def _images(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x.get("link") or x["original"],
                "",
                {"image_url": x.get("original"), "thumbnail": x.get("thumbnail"), "source": x.get("source")},
            )
            for x in await self._get("images_results", query, limit, tbm="isch")
            if x.get("original")
        ]

    async def _videos(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title", ""),
                x["link"],
                x.get("snippet", ""),
                {
                    "source": x.get("channel") or x.get("source"),
                    "duration": x.get("duration"),
                    "published": x.get("date"),
                },
            )
            for x in await self._get("video_results", query, limit, tbm="vid")
            if x.get("link")
        ]

    async def _places(self, query: str, limit: int) -> list[SearchResult]:
        data = await self._get("local_results", query, limit, engine="google_maps", type="search")
        return [
            R(
                x.get("title", ""),
                x.get("website") or x.get("link") or "",
                x.get("type", ""),
                {
                    "address": x.get("address"),
                    "lat": _g(x, "gps_coordinates", "latitude"),
                    "lng": _g(x, "gps_coordinates", "longitude"),
                    "rating": x.get("rating"),
                    "phone": x.get("phone"),
                },
            )
            for x in data
        ]


class Exa(SearchProvider):
    """Exa (search built for AI agents): web and news; snippets are Exa's highlights of each page."""

    name, needs_key = "exa", True
    kinds = frozenset({"web", "news"})
    _URL = "https://api.exa.ai/search"
    _HIGHLIGHT_JOIN = " … "

    async def _post(self, query: str, limit: int, **extra: Any) -> list[dict[str, Any]]:
        body: dict[str, Any] = {
            "query": query,
            "numResults": limit,
            "type": "auto",
            "contents": {"highlights": True},
            **extra,
        }
        if self.safe_search:
            body["moderation"] = True
        r = await self._request("POST", self._URL, json=body, headers={"x-api-key": self.api_key})
        return [x for x in r.json().get("results", []) if x.get("url")]

    def _result(self, x: dict[str, Any]) -> SearchResult:
        highlights = [h for h in (x.get("highlights") or []) if isinstance(h, str)]
        snippet = self._HIGHLIGHT_JOIN.join(highlights) or (x.get("text") or "")
        return R(
            x.get("title") or "", x["url"], snippet, {"published": x.get("publishedDate"), "source": x.get("author")}
        )

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        return [self._result(x) for x in await self._post(query, limit)]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        return [self._result(x) for x in await self._post(query, limit, category="news")]


class Firecrawl(SearchProvider):
    """Firecrawl search (v2): web, news and images. Its plan bills about 2 credits per 10 results."""

    name, needs_key = "firecrawl", True
    kinds = frozenset({"web", "news", "images"})
    _URL = "https://api.firecrawl.dev/v2/search"

    async def _post(self, query: str, limit: int, source: str) -> list[dict[str, Any]]:
        r = await self._request(
            "POST",
            self._URL,
            json={"query": query, "limit": limit, "sources": [{"type": source}]},
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        body = r.json()
        if body.get("success") is False:
            raise SearchError(
                f"The '{self.name}' provider could not answer the search.", failure=ProviderFailure.BAD_REPLY
            )
        found = (body.get("data") or {}).get(source) or []
        return [x for x in found if isinstance(x, dict)]

    async def _web(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(x.get("title") or "", x["url"], x.get("description") or "")
            for x in await self._post(query, limit, "web")
            if x.get("url")
        ]

    async def _news(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(
                x.get("title") or "",
                x["url"],
                x.get("snippet") or "",
                {"published": x.get("date"), "thumbnail": x.get("imageUrl")},
            )
            for x in await self._post(query, limit, "news")
            if x.get("url")
        ]

    async def _images(self, query: str, limit: int) -> list[SearchResult]:
        return [
            R(x.get("title") or "", x.get("url") or x["imageUrl"], "", {"image_url": x.get("imageUrl")})
            for x in await self._post(query, limit, "images")
            if x.get("imageUrl")
        ]


PROVIDERS = {c.name: c for c in (DuckDuckGo, SearXNG, Brave, Tavily, Serper, SerpApi, Exa, Firecrawl)}

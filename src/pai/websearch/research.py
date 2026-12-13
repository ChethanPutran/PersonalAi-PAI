"""Academic search without an API key: arXiv (papers) and Semantic Scholar (scholarly publications)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from .providers.base import SearchError

_ATOM = "{http://www.w3.org/2005/Atom}"


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


async def _get(client: httpx.AsyncClient | None, url: str, timeout: float, **kw: Any) -> httpx.Response:
    try:
        if client is not None:
            r = await client.get(url, timeout=timeout, **kw)
        else:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
                r = await c.get(url, **kw)
        r.raise_for_status()
        return r
    except httpx.HTTPStatusError as exc:
        raise SearchError(f"{url.split('/')[2]} answered HTTP {exc.response.status_code}.") from None
    except httpx.HTTPError as exc:
        raise SearchError(f"{url.split('/')[2]} could not be reached ({type(exc).__name__}).") from None


async def search_papers(
    query: str, limit: int, *, timeout: float = 10.0, client: httpx.AsyncClient | None = None
) -> list[dict[str, Any]]:
    """arXiv: preprints with abstract, authors, date, PDF link."""
    r = await _get(
        client,
        "https://export.arxiv.org/api/query",
        timeout,
        params={"search_query": f"all:{query}", "start": 0, "max_results": limit, "sortBy": "relevance"},
    )
    if "<!DOCTYPE" in r.text or "<!ENTITY" in r.text:  # never feed entity definitions to the XML parser
        raise SearchError("arXiv returned a reply that could not be read.")
    try:
        root = ET.fromstring(r.text)
    except ET.ParseError:
        raise SearchError("arXiv returned a reply that could not be read.") from None
    out = []
    for e in root.findall(f"{_ATOM}entry"):
        pdf = next((link.get("href") for link in e.findall(f"{_ATOM}link") if link.get("title") == "pdf"), "")
        out.append(
            {
                "title": _clean(e.findtext(f"{_ATOM}title")),
                "url": _clean(e.findtext(f"{_ATOM}id")),
                "authors": [_clean(a.findtext(f"{_ATOM}name")) for a in e.findall(f"{_ATOM}author")][:10],
                "published": _clean(e.findtext(f"{_ATOM}published"))[:10],
                "abstract": _clean(e.findtext(f"{_ATOM}summary"))[:1200],
                "pdf_url": pdf or "",
                "source": "arxiv",
            }
        )
    return out[:limit]


async def search_scholar(
    query: str,
    limit: int,
    *,
    api_key: str | None = None,
    timeout: float = 10.0,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Semantic Scholar: publications of any kind with venue, year and citation count."""
    r = await _get(
        client,
        "https://api.semanticscholar.org/graph/v1/paper/search",
        timeout,
        params={
            "query": query,
            "limit": limit,
            "fields": "title,year,authors,abstract,url,venue,citationCount,externalIds,openAccessPdf",
        },
        headers={"x-api-key": api_key} if api_key else {},
    )
    try:
        data = r.json().get("data") or []
        return [
            {
                "title": _clean(p.get("title")),
                "url": p.get("url") or "",
                "authors": [a.get("name", "") for a in p.get("authors", [])][:10],
                "year": p.get("year"),
                "venue": _clean(p.get("venue")),
                "citations": p.get("citationCount"),
                "abstract": _clean(p.get("abstract"))[:1200],
                "doi": (p.get("externalIds") or {}).get("DOI"),
                "pdf_url": (p.get("openAccessPdf") or {}).get("url") or "",
                "source": "semantic_scholar",
            }
            for p in data
        ][:limit]
    except (ValueError, AttributeError, TypeError):
        raise SearchError("Semantic Scholar returned a reply that could not be read.") from None

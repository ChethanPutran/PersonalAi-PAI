"""The capabilities of the built-in ``web_search`` plugin: handlers and schemas (declared in ``pai.websearch.plugin``)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pai.common.extent import MAY_BE_PART
from pai.orchestration.builtin_capabilities import BuiltinCapability

OUTPUT = {
    "type": "object",
    "properties": {
        **MAY_BE_PART,
        "provider": {"type": "string"},
        "query": {"type": "string"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "url": {"type": "string"}, "snippet": {"type": "string"}},
            },
        },
    },
}


_S = {"type": "string"}
_PAPER = {
    "type": "object",
    "properties": {"title": _S, "url": _S, "authors": {"type": "array", "items": _S}},
    "additionalProperties": True,
}
_RESEARCH_OUT = {
    "type": "object",
    "properties": {**MAY_BE_PART, "source": _S, "query": _S, "note": _S, "results": {"type": "array", "items": _PAPER}},
}
_PAGE_OUT = {
    "type": "object",
    "properties": {
        "url": _S,
        "final_url": _S,
        "status": {"type": "integer"},
        "content_type": _S,
        "title": _S,
        "description": _S,
        "canonical_url": _S,
    },
    "additionalProperties": True,
}
_RESOLVE_OUT = {
    "type": "object",
    "properties": {
        "url": _S,
        "final_url": _S,
        "canonical_url": _S,
        "status": {"type": "integer"},
        "redirects": {
            "type": "array",
            "items": {"type": "object", "properties": {"url": _S, "status": {"type": "integer"}}},
        },
    },
}


def _q(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    props: dict[str, Any] = {
        "query": {"type": "string", "description": "What to search for."},
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 20,
            "description": "Most results to return; the default and the upper limit are set by the admin (5 unless "
            "changed).",
        },
        **(extra or {}),
    }
    return {"type": "object", "properties": props, "required": ["query"]}


def build_web_search_capabilities(service: Any) -> list[BuiltinCapability]:
    def kind_handler(kind: str) -> Callable[..., Awaitable[Any]]:
        async def _h(params: dict[str, Any], **_: Any) -> Any:
            return await service.search(str(params.get("query") or ""), params.get("limit"), kind)

        return _h

    async def _papers(params: dict[str, Any], **_: Any) -> Any:
        return await service.papers(str(params.get("query") or ""), params.get("limit"))

    async def _scholar(params: dict[str, Any], **_: Any) -> Any:
        return await service.scholar(str(params.get("query") or ""), params.get("limit"))

    async def _meta(params: dict[str, Any], **_: Any) -> Any:
        return await service.page_metadata(str(params.get("url") or ""))

    async def _resolve(params: dict[str, Any], **_: Any) -> Any:
        return await service.resolve_url(str(params.get("url") or ""))

    def cap(
        id_: str,
        desc: str,
        params: dict[str, Any],
        handler: Callable[..., Awaitable[Any]],
        output: dict[str, Any] | None = None,
        confirm: str = "",
    ) -> BuiltinCapability:
        return BuiltinCapability(
            id=id_,
            description=desc,
            parameters=params,
            handler=handler,
            output=output,
            timeout_seconds=30,
            requires_confirmation=bool(confirm),
            confirmation_reason=confirm,
        )

    url_param = {
        "type": "object",
        "properties": {"url": {"type": "string", "description": "A full http(s) link."}},
        "required": ["url"],
    }
    ask = "PAI will open this link from the server to read it. Confirm that you want to open it."
    return [
        cap(
            "web.search",
            "Search the web for current information. Returns result titles, links and snippets (untrusted web text).",
            _q(),
            kind_handler("web"),
            OUTPUT,
        ),
        cap(
            "web.search_news",
            "Search recent news articles: title, link and snippet, plus `source` and `published` when the provider "
            "gives them.",
            _q(),
            kind_handler("news"),
            OUTPUT,
        ),
        cap(
            "web.search_images",
            "Find images on the web: page title and link, plus `image_url` and `thumbnail` when the provider gives "
            "them.",
            _q(),
            kind_handler("images"),
            OUTPUT,
        ),
        cap(
            "web.search_videos",
            "Find videos on the web: title and link, plus `source` (channel), `duration` and `published` when given.",
            _q(),
            kind_handler("videos"),
            OUTPUT,
        ),
        cap(
            "web.search_places",
            "Find businesses and places by name or kind (address, rating, coordinates when the provider gives them). It "
            "does not know where the user is, so 'near me' finds nothing: use location.get and maps.search_nearby.",
            _q(),
            kind_handler("places"),
            OUTPUT,
        ),
        cap(
            "research.search_papers",
            "Search academic preprints on arXiv (title, authors, abstract, PDF link).",
            _q(),
            _papers,
            _RESEARCH_OUT,
        ),
        cap(
            "research.search_scholar",
            "Search scholarly publications on Semantic Scholar (venue, year, citations, abstract).",
            _q(),
            _scholar,
            _RESEARCH_OUT,
        ),
        cap(
            "web.get_page_metadata",
            "Read a web page's title, description, canonical link, author, language and date WITHOUT opening a browser. "
            "Use it for 'open this page and get/save its title or description'; use a browser capability only to click, type or see the page.",
            url_param,
            _meta,
            _PAGE_OUT,
            confirm=ask,
        ),
        cap(
            "web.resolve_url",
            "Follow a link's redirects and return its final and canonical address.",
            url_param,
            _resolve,
            _RESOLVE_OUT,
            confirm=ask,
        ),
    ]

"""The Exa and Firecrawl web search providers: what each sends and how each reply becomes results.

Every call goes to an ``httpx.MockTransport``; nothing leaves the machine.
"""

import json

import httpx
import pytest

from pai.common.provider import ProviderFailure, ReadinessState
from pai.websearch.providers.base import SearchError
from pai.websearch.providers.impl import Exa, Firecrawl


def _client(reply, seen):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_exa_sends_the_key_in_its_header_and_joins_highlights_into_the_snippet():
    seen = []
    reply = {
        "results": [
            {"title": "A", "url": "https://a", "highlights": ["one", "two"], "publishedDate": "2026-12-01"},
            {"title": "no url"},
        ]
    }
    p = Exa(api_key="EXA-KEY", client=_client(reply, seen))
    (r,) = await p.search("pai", 3)
    assert (r.title, r.url, r.snippet) == ("A", "https://a", "one … two")
    assert r.as_dict()["published"] == "2026-12-01"
    req = seen[0]
    body = json.loads(req.content)
    assert str(req.url) == "https://api.exa.ai/search" and req.headers["x-api-key"] == "EXA-KEY"
    assert body["query"] == "pai" and body["numResults"] == 3 and body["contents"] == {"highlights": True}
    assert body["moderation"] is True and "category" not in body
    assert "EXA-KEY" not in str(req.url)


async def test_exa_news_asks_for_the_news_category_and_falls_back_to_page_text():
    seen = []
    p = Exa(api_key="k", safe_search=False, client=_client({"results": [{"url": "https://n", "text": "body"}]}, seen))
    (r,) = await p.search("q", 2, "news")
    body = json.loads(seen[0].content)
    assert body["category"] == "news" and "moderation" not in body and r.snippet == "body" and r.title == ""


async def test_exa_cannot_search_images_and_says_so():
    with pytest.raises(SearchError) as e:
        await Exa(api_key="k").search("q", 1, "images")
    assert e.value.failure is ProviderFailure.UNSUPPORTED


async def test_exa_out_of_credits_is_a_rate_limit_failure_that_fails_over():
    p = Exa(api_key="k", client=_client(httpx.Response(402, json={"error": "no credits"}), []))
    with pytest.raises(SearchError) as e:
        await p.search("q", 1)
    assert e.value.failure is ProviderFailure.RATE_LIMITED and e.value.fails_over


@pytest.mark.parametrize(
    "kind,data,expected",
    [
        ("web", {"web": [{"title": "W", "url": "https://w", "description": "d"}]}, ("W", "https://w", "d")),
        (
            "news",
            {"news": [{"title": "N", "url": "https://n", "snippet": "s", "date": "1 day ago"}]},
            ("N", "https://n", "s"),
        ),
        (
            "images",
            {"images": [{"title": "I", "imageUrl": "https://img", "url": "https://page"}]},
            ("I", "https://page", ""),
        ),
    ],
)
async def test_firecrawl_asks_for_one_source_and_reads_that_list(kind, data, expected):
    seen = []
    p = Firecrawl(api_key="FC-KEY", client=_client({"success": True, "data": data, "creditsUsed": 2}, seen))
    (r,) = await p.search("q", 4, kind)
    assert (r.title, r.url, r.snippet) == expected
    req = seen[0]
    assert str(req.url) == "https://api.firecrawl.dev/v2/search" and req.headers["authorization"] == "Bearer FC-KEY"
    assert json.loads(req.content) == {"query": "q", "limit": 4, "sources": [{"type": kind}]}


async def test_firecrawl_unsuccessful_reply_is_a_bad_reply():
    p = Firecrawl(api_key="k", client=_client({"success": False, "error": "x"}, []))
    with pytest.raises(SearchError) as e:
        await p.search("q", 1)
    assert e.value.failure is ProviderFailure.BAD_REPLY


async def test_firecrawl_empty_or_missing_source_is_no_results():
    p = Firecrawl(api_key="k", client=_client({"success": True, "data": {}}, []))
    assert await p.search("q", 1) == []


def test_both_need_their_own_env_key():
    assert Exa().readiness().env_var == "WEB_SEARCH__EXA_API_KEY"
    assert Firecrawl().readiness().state is ReadinessState.MISSING_KEY
    assert Firecrawl().readiness().env_var == "WEB_SEARCH__FIRECRAWL_API_KEY"
    assert sorted(Exa().operations()) == ["news", "web"]
    assert sorted(Firecrawl().operations()) == ["images", "news", "web"]

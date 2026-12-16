import httpx
import pytest

from pai.config.models.web_search import SEARCH_PROVIDERS, WebSearchConfig
from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.websearch.handlers import build_web_search_capabilities as _raw_build_web_search_capabilities
from pai.websearch.plugin import PLUGIN as _P_web
from pai.websearch.plugin import WEB_SEARCH_PLUGIN_ID, web_search_plugin_info
from pai.websearch.providers.base import SearchError
from pai.websearch.providers.impl import PROVIDERS
from pai.websearch.service import WebSearchService, build_provider


def build_web_search_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_web.stamped(_raw_build_web_search_capabilities(*a, **k))


def test_eight_providers_match_the_config_enum():
    assert set(PROVIDERS) == {p.value for p in SEARCH_PROVIDERS} and len(PROVIDERS) == 8  # auto is a mode


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,payload",
    [
        ("brave", {"web": {"results": [{"title": "T", "url": "https://a", "description": "d"}]}}),
        ("tavily", {"results": [{"title": "T", "url": "https://a", "content": "d"}]}),
        ("serper", {"organic": [{"title": "T", "link": "https://a", "snippet": "d"}]}),
        ("serpapi", {"organic_results": [{"title": "T", "link": "https://a", "snippet": "d"}]}),
        ("searxng", {"results": [{"title": "T", "url": "https://a", "content": "d"}]}),
        ("exa", {"results": [{"title": "T", "url": "https://a", "highlights": ["d"]}]}),
        ("firecrawl", {"success": True, "data": {"web": [{"title": "T", "url": "https://a", "description": "d"}]}}),
    ],
)
async def test_json_providers_map_their_reply(name, payload):
    p = PROVIDERS[name](api_key="k", base_url="http://s", client=_client(lambda r: httpx.Response(200, json=payload)))
    (r,) = await p.search("q", 5)
    assert (r.title, r.url, r.snippet) == ("T", "https://a", "d")


@pytest.mark.asyncio
async def test_duckduckgo_parses_html_and_unwraps_redirects():
    html = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fex.com%2Fx">Ex <b>1</b></a>'
        '<a class="result__snippet" href="#">A &amp; B</a>'
    )
    p = PROVIDERS["duckduckgo"](client=_client(lambda r: httpx.Response(200, text=html)))
    (r,) = await p.search("q", 5)
    assert r.url == "https://ex.com/x" and r.title == "Ex 1" and r.snippet == "A & B"


@pytest.mark.asyncio
async def test_missing_key_and_http_errors_are_plain_messages():
    with pytest.raises(SearchError, match="no API key"):
        await PROVIDERS["brave"]().search("q", 3)
    with pytest.raises(SearchError, match="searxng_url"):
        await PROVIDERS["searxng"]().search("q", 3)
    p = PROVIDERS["tavily"](api_key="k", client=_client(lambda r: httpx.Response(429)))
    with pytest.raises(SearchError, match="HTTP 429"):
        await p.search("q", 3)


def test_switching_provider_rebuilds_without_restart():
    class S:  # secrets
        web_search_brave_api_key = "bk"

    svc = WebSearchService(WebSearchConfig(), S())
    assert svc.provider.name == "duckduckgo"
    svc.reconfigure(WebSearchConfig(provider="brave"))
    assert svc.provider.name == "brave" and svc.provider.api_key == "bk"
    assert build_provider(WebSearchConfig(provider="serper"), S()).api_key is None


def test_plugin_is_built_in_and_capability_needs_enabling():
    info = web_search_plugin_info()
    assert (
        info.builtin
        and info.id == WEB_SEARCH_PLUGIN_ID
        and tuple(info.capabilities) == __import__("pai.websearch.plugin", fromlist=["x"]).WEB_SEARCH_CAPABILITIES
    )
    cap = build_web_search_capabilities(object())[0]
    assert cap.id == "web.search" and cap.plugin_id == WEB_SEARCH_PLUGIN_ID and cap.requires_user_enable
    reg = BuiltinCapabilityRegistry()
    reg.register(cap)
    assert reg.describe_with_schema()["web.search"]["requires_user_enable"] is True


# ---- kinds ---------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,kind,payload,url,extra",
    [
        (
            "brave",
            "news",
            {
                "results": [
                    {
                        "title": "N",
                        "url": "https://n",
                        "description": "d",
                        "age": "1h",
                        "meta_url": {"hostname": "n.com"},
                    }
                ]
            },
            "https://n",
            ("source", "n.com"),
        ),
        (
            "brave",
            "images",
            {
                "results": [
                    {
                        "title": "I",
                        "url": "https://p",
                        "properties": {"url": "https://img"},
                        "thumbnail": {"src": "https://t"},
                    }
                ]
            },
            "https://p",
            ("image_url", "https://img"),
        ),
        ("brave", "videos", {"results": [{"title": "V", "url": "https://v", "description": "d"}]}, "https://v", None),
        (
            "serper",
            "news",
            {"news": [{"title": "N", "link": "https://n", "snippet": "s", "source": "BBC", "date": "1d"}]},
            "https://n",
            ("source", "BBC"),
        ),
        (
            "serper",
            "images",
            {"images": [{"title": "I", "imageUrl": "https://img", "link": "https://p"}]},
            "https://p",
            ("image_url", "https://img"),
        ),
        (
            "serper",
            "videos",
            {"videos": [{"title": "V", "link": "https://v", "channel": "C"}]},
            "https://v",
            ("source", "C"),
        ),
        (
            "serper",
            "places",
            {
                "places": [
                    {
                        "title": "Cafe",
                        "address": "1 St",
                        "latitude": 1.5,
                        "longitude": 2.5,
                        "rating": 4.5,
                        "website": "https://c",
                    }
                ]
            },
            "https://c",
            ("lat", 1.5),
        ),
        (
            "serpapi",
            "news",
            {"news_results": [{"title": "N", "link": "https://n", "source": {"name": "X"}}]},
            "https://n",
            ("source", "X"),
        ),
        (
            "serpapi",
            "images",
            {"images_results": [{"title": "I", "original": "https://img", "link": "https://p"}]},
            "https://p",
            ("image_url", "https://img"),
        ),
        ("serpapi", "videos", {"video_results": [{"title": "V", "link": "https://v"}]}, "https://v", None),
        (
            "serpapi",
            "places",
            {
                "local_results": [
                    {"title": "Cafe", "address": "1 St", "gps_coordinates": {"latitude": 3, "longitude": 4}}
                ]
            },
            "",
            ("lng", 4),
        ),
        (
            "tavily",
            "news",
            {"results": [{"title": "N", "url": "https://n", "content": "c", "published_date": "2026"}]},
            "https://n",
            ("published", "2026"),
        ),
        ("tavily", "images", {"images": ["https://img"]}, "https://img", ("image_url", "https://img")),
        (
            "searxng",
            "places",
            {"results": [{"title": "P", "url": "https://p", "latitude": 9, "longitude": 8}]},
            "https://p",
            ("lat", 9),
        ),
        (
            "searxng",
            "images",
            {"results": [{"title": "I", "url": "https://p", "img_src": "https://img"}]},
            "https://p",
            ("image_url", "https://img"),
        ),
    ],
)
async def test_other_kinds_map_their_reply(name, kind, payload, url, extra):
    p = PROVIDERS[name](api_key="k", base_url="http://s", client=_client(lambda r: httpx.Response(200, json=payload)))
    (r,) = await p.search("q", 5, kind)
    assert r.url == url
    if extra:
        assert r.as_dict()[extra[0]] == extra[1]


@pytest.mark.asyncio
async def test_unsupported_kind_names_the_providers_that_can():
    svc = WebSearchService(WebSearchConfig(provider="duckduckgo"))
    with pytest.raises(SearchError) as e:
        await svc.search("q", kind="images")
    assert (
        "duckduckgo" in str(e.value) and "serper" in str(e.value) and "duckduckgo," not in str(e.value).split("can:")[1]
    )


# ---- research --------------------------------------------------------------------------------------------------------

ARXIV = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1</id><title> A  Paper
</title><summary>Abstract here</summary><published>2024-01-02T00:00:00Z</published>
<author><name>Ann</name></author><link title="pdf" href="http://arxiv.org/pdf/1"/></entry></feed>"""


@pytest.mark.asyncio
async def test_arxiv_and_semantic_scholar():
    from pai.websearch import research

    (p,) = await research.search_papers("x", 3, client=_client(lambda r: httpx.Response(200, text=ARXIV)))
    assert (
        p["title"] == "A Paper"
        and p["authors"] == ["Ann"]
        and p["pdf_url"].endswith("/pdf/1")
        and p["published"] == "2024-01-02"
    )
    data = {
        "data": [
            {
                "title": "S",
                "year": 2020,
                "authors": [{"name": "Bo"}],
                "citationCount": 7,
                "externalIds": {"DOI": "10/x"},
                "url": "https://s",
            }
        ]
    }
    (s,) = await research.search_scholar("x", 3, client=_client(lambda r: httpx.Response(200, json=data)))
    assert (s["year"], s["citations"], s["doi"], s["authors"]) == (2020, 7, "10/x", ["Bo"])


@pytest.mark.asyncio
async def test_arxiv_refuses_entity_definitions():
    from pai.websearch import research

    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><feed xmlns="http://www.w3.org/2005/Atom"/>'
    with pytest.raises(SearchError):
        await research.search_papers("x", 3, client=_client(lambda r: httpx.Response(200, text=evil)))


# ---- fetching (SSRF guard) -------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://10.0.0.5/x",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://0.0.0.0/",
        "file:///etc/passwd",
        "ftp://example.com/",
        "http://user:pw@example.com/",
        "gopher://x/",
    ],
)
async def test_private_and_odd_urls_are_refused(url):
    from pai.websearch.fetch import FetchError, check_url

    with pytest.raises(FetchError):
        await check_url(url)


@pytest.mark.asyncio
async def test_public_literal_ip_is_allowed_and_each_redirect_hop_is_checked(monkeypatch):
    from pai.websearch import fetch as f

    assert await f.check_url("http://93.184.216.34/x") == "http://93.184.216.34/x"

    def handler(req):
        if req.url.host == "93.184.216.34":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
        return httpx.Response(200, text="secret")

    with pytest.raises(f.FetchError, match="private"):
        await f.fetch("http://93.184.216.34/", client=_client(handler))


@pytest.mark.asyncio
async def test_resolve_follows_redirects_and_reads_canonical():
    from pai.websearch import fetch as f

    html = '<html lang="en"><head><title> My  Page </title><meta property="og:description" content="Desc &amp; more"><link rel="canonical" href="/real"></head></html>'

    def handler(req):
        if req.url.path == "/short":
            return httpx.Response(301, headers={"location": "/page"})
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    got = await f.fetch("http://93.184.216.34/short", client=_client(handler))
    assert got.final_url.endswith("/page") and got.chain == [{"url": "http://93.184.216.34/short", "status": 301}]
    meta = f.parse_metadata(got.text, got.final_url)
    assert (
        meta["title"] == "My Page"
        and meta["description"] == "Desc & more"
        and meta["canonical_url"] == "http://93.184.216.34/real"
    )
    assert meta["language"] == "en"


@pytest.mark.asyncio
async def test_too_many_redirects_and_size_cap():
    from pai.websearch import fetch as f

    with pytest.raises(f.FetchError, match="redirects"):
        await f.fetch(
            "http://93.184.216.34/", client=_client(lambda r: httpx.Response(302, headers={"location": "/again"}))
        )
    big = await f.fetch(
        "http://93.184.216.34/",
        max_bytes=100,
        client=_client(lambda r: httpx.Response(200, text="x" * 1000, headers={"content-type": "text/html"})),
    )
    assert big.truncated and len(big.text) == 100


def test_all_nine_capabilities_and_the_two_url_readers_ask_first():
    from pai.websearch.plugin import WEB_SEARCH_CAPABILITIES

    caps = {c.id: c for c in build_web_search_capabilities(object())}
    assert tuple(caps) == WEB_SEARCH_CAPABILITIES and len(caps) == 9
    assert {i for i, c in caps.items() if c.requires_confirmation} == {"web.get_page_metadata", "web.resolve_url"}
    assert all(c.plugin_id == WEB_SEARCH_PLUGIN_ID and c.requires_user_enable for c in caps.values())


@pytest.mark.asyncio
async def test_research_and_url_capabilities_return_what_their_declared_output_says(monkeypatch):
    """Output shapes are promises the planner relies on: run the handlers (network mocked) and validate the results."""
    import jsonschema

    from pai.websearch import fetch as page_fetch
    from pai.websearch import research
    from pai.websearch import service as service_mod

    orig_papers, orig_scholar = research.search_papers, research.search_scholar
    data = {
        "data": [
            {
                "title": "S",
                "year": 2020,
                "authors": [{"name": "Bo"}],
                "citationCount": 7,
                "externalIds": {"DOI": "10/x"},
                "url": "https://s",
            }
        ]
    }

    async def papers(q, n, **k):
        return await orig_papers(q, n, client=_client(lambda r: httpx.Response(200, text=ARXIV)))

    async def scholar(q, n, **k):
        return await orig_scholar(q, n, client=_client(lambda r: httpx.Response(200, json=data)))

    async def fetch(url, **k):
        return page_fetch.Fetched(
            final_url="https://x.test/final",
            status=200,
            chain=[{"url": url, "status": 301}],
            content_type="text/html",
            text="<html><head><title>T</title><meta name='description' content='D'>"
            "<link rel='canonical' href='/c'></head></html>",
        )

    monkeypatch.setattr(service_mod.research, "search_papers", papers)
    monkeypatch.setattr(service_mod.research, "search_scholar", scholar)
    monkeypatch.setattr(service_mod.page_fetch, "fetch", fetch)
    caps = {c.id: c for c in build_web_search_capabilities(WebSearchService(WebSearchConfig(), type("S", (), {})()))}
    for cap_id, params in {
        "research.search_papers": {"query": "x"},
        "research.search_scholar": {"query": "x"},
        "web.get_page_metadata": {"url": "https://x.test/a"},
        "web.resolve_url": {"url": "https://x.test/a"},
    }.items():
        out = await caps[cap_id].handler(params, user_id="u1")
        assert caps[cap_id].output is not None, cap_id
        jsonschema.validate(out, caps[cap_id].output)

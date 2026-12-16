"""web search with ``provider: auto`` (PAI-BIP-010): failover, kinds only some providers offer, readiness and probes.
Every provider talks to a fake transport; nothing leaves the machine."""

import httpx
import pytest

from pai.common.provider import ProviderFailure, ReadinessState
from pai.config.models.web_search import WebSearchConfig
from pai.websearch.providers.base import SearchError
from pai.websearch.service import PROBE_QUERY, WebSearchService

KEYS = type("S", (), {"web_search_brave_api_key": "BRAVE-SECRET", "web_search_serper_api_key": "SERPER-SECRET"})()
BRAVE_WEB = {"web": {"results": [{"title": "B", "url": "https://b", "description": "d"}]}}
SERPER_PLACES = {"places": [{"title": "Cafe", "website": "https://cafe", "category": "cafe", "address": "1 Road"}]}
DDG_HTML = '<a class="result__a" href="https://ddg.example/x">D</a><a class="result__snippet" href="#">s</a>'


def client(reply, seen=None):
    def handler(req: httpx.Request):
        if seen is not None:
            seen.append(str(req.url))
        return reply(req) if callable(reply) else httpx.Response(200, json=reply)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def auto(order, secrets=KEYS, **cfg):
    return WebSearchService(WebSearchConfig(provider="auto", auto_order=order, **cfg), secrets)


async def test_a_failing_provider_fails_over_to_the_next_ready_one():
    s = auto(["brave", "duckduckgo"])
    s.providers["brave"]._client = client(lambda r: httpx.Response(503))
    s.providers["duckduckgo"]._client = client(lambda r: httpx.Response(200, text=DDG_HTML))
    out = await s.search("pai")
    assert out["provider"] == "duckduckgo" and out["results"][0]["url"] == "https://ddg.example/x"
    assert out["providers_tried"] == [
        {"provider": "brave", "failure": "server_error", "message": "The 'brave' search provider answered HTTP 503."}
    ]
    assert "SECRET" not in str(out)


async def test_a_rejected_key_fails_over_and_is_shown_on_readiness():
    s = auto(["brave", "duckduckgo"])
    s.providers["brave"]._client = client(lambda r: httpx.Response(401))
    s.providers["duckduckgo"]._client = client(lambda r: httpx.Response(200, text=DDG_HTML))
    assert (await s.search("pai"))["provider"] == "duckduckgo"
    brave = {r.provider: r for r in s.readiness()}["brave"]
    assert brave.state is ReadinessState.COOLING_DOWN and brave.last_failure_kind is ProviderFailure.AUTH


async def test_a_kind_only_some_providers_offer_skips_the_others():
    s = auto(["brave", "duckduckgo", "serper"])  # brave and duckduckgo cannot search places
    seen = []
    s.providers["brave"]._client = client(BRAVE_WEB, seen)
    s.providers["duckduckgo"]._client = client(lambda r: httpx.Response(200, text=DDG_HTML), seen)
    s.providers["serper"]._client = client(SERPER_PLACES)
    out = await s.search("cafe", kind="places")
    assert out["provider"] == "serper" and out["results"][0]["title"] == "Cafe" and seen == []
    assert "providers_tried" not in out  # skipped (cannot do it) is not "tried"


async def test_videos_with_no_provider_able_says_which_were_considered():
    s = auto(["duckduckgo", "tavily"], secrets=None)
    with pytest.raises(SearchError) as e:
        await s.search("q", kind="videos")
    assert e.value.failure is ProviderFailure.NOT_CONFIGURED
    assert "duckduckgo: cannot do 'videos'" in str(e.value) and "WEB_SEARCH__TAVILY_API_KEY" in str(e.value)


async def test_no_results_is_returned_as_the_answer():
    s = auto(["brave", "duckduckgo"])
    ddg = []
    s.providers["brave"]._client = client({"web": {"results": []}})
    s.providers["duckduckgo"]._client = client(lambda r: httpx.Response(200, text=DDG_HTML), ddg)
    out = await s.search("nothing matches this")
    assert out["provider"] == "brave" and out["results"] == [] and ddg == []


async def test_a_bad_request_is_not_sent_to_the_next_paid_provider():
    s = auto(["brave", "serper"])
    serper = []
    s.providers["brave"]._client = client(lambda r: httpx.Response(422))
    s.providers["serper"]._client = client({"organic": []}, serper)
    with pytest.raises(SearchError, match="HTTP 422"):
        await s.search("q")
    assert serper == []


def test_the_default_order_is_free_and_searxng_waits_for_its_url():
    s = WebSearchService(WebSearchConfig(provider="auto"), KEYS)
    assert s.chain.order == ["duckduckgo", "searxng"]
    ready = {r.provider: r for r in s.readiness()}
    assert ready["searxng"].state is ReadinessState.MISSING_URL and ready["duckduckgo"].state is ReadinessState.READY
    assert ready["brave"].state is ReadinessState.READY and ready["tavily"].env_var == "WEB_SEARCH__TAVILY_API_KEY"
    bad = WebSearchService(WebSearchConfig(provider="duckduckgo", searxng_url="javascript:alert(1)"))
    assert {r.provider: r for r in bad.readiness()}["searxng"].state is ReadinessState.INVALID_URL
    assert len(s.readiness()) == 8 and "BRAVE-SECRET" not in str([r.model_dump() for r in s.readiness()])


async def test_a_named_provider_is_unchanged():
    s = WebSearchService(WebSearchConfig(provider="brave"), KEYS)
    s.provider._client = client(lambda r: httpx.Response(503))
    with pytest.raises(SearchError, match="HTTP 503") as e:
        await s.search("q")
    assert s.chain is None and e.value.failure is ProviderFailure.SERVER_ERROR
    assert s.reconfigure(WebSearchConfig(provider="auto", auto_order=["serper", "brave"])) == "auto: serper, brave"


async def test_a_probe_sends_one_fixed_query_with_limit_one_and_leaves_readiness_alone():
    s = WebSearchService(WebSearchConfig(provider="duckduckgo"), KEYS)
    seen = []
    s.providers["brave"]._client = client(lambda r: (seen.append(r), httpx.Response(429))[1])
    r = await s.probe("brave")
    assert not r.ok and r.failure is ProviderFailure.RATE_LIMITED and len(seen) == 1
    assert seen[0].url.params["q"] == PROBE_QUERY and seen[0].url.params["count"] == "1"
    assert {x.provider: x for x in s.readiness()}["brave"].state is ReadinessState.READY


async def test_metered_providers_are_counted_skipped_when_used_up_and_a_reload_keeps_the_counts(tmp_path):
    usage = tmp_path / "web_search.json"
    cfg = WebSearchConfig(
        provider="auto",
        auto_order=["brave", "duckduckgo"],
        auto_strategy="weighted",
        quotas={"brave": {"limit": 2, "period": "month"}},
    )
    s = WebSearchService(cfg, KEYS, usage_path=usage)
    s.providers["brave"]._client = client(BRAVE_WEB)
    s.providers["duckduckgo"]._client = client(lambda r: httpx.Response(200, text=DDG_HTML))
    assert (await s.search("a"))["provider"] == "brave"
    assert s.reconfigure(cfg) == "auto: brave, duckduckgo (weighted)"  # a reload builds a new chain, same counts
    s.providers["brave"]._client = client(BRAVE_WEB)
    s.providers["duckduckgo"]._client = client(lambda r: httpx.Response(200, text=DDG_HTML))
    assert (await s.search("b"))["provider"] == "brave"
    assert (await s.search("c"))["provider"] == "duckduckgo"
    brave = {r.provider: r for r in s.readiness()}["brave"]
    assert brave.state is ReadinessState.QUOTA_EXHAUSTED and brave.quota.used == 2 and brave.quota.limit == 2
    assert s.mode()["strategy"] == "weighted" and usage.exists()
    assert WebSearchService(cfg, KEYS, usage_path=usage).ledger.used("brave", cfg.quota_map()["brave"]) == 2


async def test_quotas_do_not_change_a_named_provider():
    cfg = WebSearchConfig(provider="brave", quotas={"brave": {"limit": 1}})
    s = WebSearchService(cfg, KEYS)
    s.provider._client = client(BRAVE_WEB)
    for _ in range(3):
        assert (await s.search("q"))["provider"] == "brave"
    assert s.mode()["strategy"] is None

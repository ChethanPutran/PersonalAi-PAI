"""Calls to outside services (web search, maps, page fetch) are traced by host, never by full URL (it carries the query and keys)."""

import httpx
import pytest

from pai.maps.providers.base import MapsError, MapsProvider
from pai.observability.outbound import host_of
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.websearch.providers.base import SearchError, SearchProvider, SearchResult


@pytest.fixture
def store():
    before, s = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(s))
    yield s
    set_tracer(before)


def _client(status=200):
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(status, json={"ok": 1})))


class _Search(SearchProvider):
    name = "demo"

    async def _web(self, query, limit):
        await self._request("GET", "https://api.example.com/v1/search?key=SECRET&q=" + query)
        return [SearchResult("t", "https://x.example/1"), SearchResult("u", "https://x.example/2")]


class _Maps(MapsProvider):
    name = "demo"
    caps = frozenset({"geocode"})

    async def _geocode(self, q):
        await self._request("GET", "https://nominatim.example.org/search?q=" + q)
        return [{"lat": 1, "lng": 2}]


def _ends(store, name):
    return [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name == name]


def test_host_of_keeps_only_the_host():
    assert host_of("https://api.example.com:8443/v1/s?key=SECRET#x") == "api.example.com"
    assert host_of("not a url") == "" and host_of("") == ""


async def test_a_search_records_provider_result_count_and_request_status_without_the_key(store):
    with get_tracer().start_trace("run", trace_id="tr"):
        out = await _Search(client=_client()).search("cats", 5)
    assert len(out) == 2
    (s,), (r,) = _ends(store, "web_search.search"), _ends(store, "web_search.request")
    assert s.attributes["result_count"] == 2 and s.attributes["provider"] == "demo" and s.error is None
    assert (
        r.attributes["host"] == "api.example.com"
        and r.attributes["status_code"] == 200
        and r.parent_span_id == s.span_id
    )
    assert "SECRET" not in repr([e.attributes for e in store.get_trace("tr")])


async def test_a_failing_search_marks_both_spans_failed(store):
    with get_tracer().start_trace("run", trace_id="tr"):
        with pytest.raises(SearchError):
            await _Search(client=_client(503)).search("cats", 5)
    (s,), (r,) = _ends(store, "web_search.search"), _ends(store, "web_search.request")
    assert r.attributes["status_code"] == 503 and r.error and s.error


async def test_a_maps_call_records_the_operation_and_its_request(store):
    with get_tracer().start_trace("run", trace_id="tr"):
        await _Maps(client=_client()).call("geocode", "paris")
    (c,), (r,) = _ends(store, "maps.call"), _ends(store, "maps.request")
    assert (
        c.attributes["operation"] == "geocode"
        and r.attributes["host"] == "nominatim.example.org"
        and r.parent_span_id == c.span_id
    )


async def test_a_failing_maps_request_is_an_error_span(store):
    with get_tracer().start_trace("run", trace_id="tr"):
        with pytest.raises(MapsError):
            await _Maps(client=_client(500)).call("geocode", "paris")
    assert _ends(store, "maps.request")[0].error and _ends(store, "maps.call")[0].error

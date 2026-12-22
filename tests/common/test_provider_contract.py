"""Web search and maps providers share one contract (pai_providers, with PAI's key naming from pai.common.provider)."""

import httpx
import pytest

from pai.common.provider import ServiceProvider
from pai.maps.geo import MapsError
from pai.maps.providers import PROVIDERS as MAP_PROVIDERS
from pai.maps.providers.base import MapsProvider
from pai.websearch.providers.base import SearchError, SearchProvider
from pai.websearch.providers.impl import PROVIDERS as SEARCH_PROVIDERS
from pai_providers import ProviderError

ALL = [(f"search:{n}", c) for n, c in SEARCH_PROVIDERS.items()] + [(f"maps:{n}", c) for n, c in MAP_PROVIDERS.items()]


def test_every_provider_is_a_service_provider_with_a_name_and_one_error_type():
    for label, cls in ALL:
        assert issubclass(cls, ServiceProvider) and cls.name, label
        assert issubclass(cls.error_class, ProviderError)
    assert issubclass(SearchError, ProviderError) and issubclass(MapsError, ProviderError)
    assert issubclass(SearchProvider, ServiceProvider) and issubclass(MapsProvider, ServiceProvider)


@pytest.mark.parametrize("label,cls", ALL, ids=[a for a, _ in ALL])
def test_health_never_calls_the_service_and_says_what_is_missing(label, cls):
    p = cls()
    h = p.health()  # no network: there is no client and no event loop here
    assert h.provider == cls.name and h.needs_key == cls.needs_key
    try:
        p.check()
        raised = False
    except ProviderError:
        raised = True
    assert h.configured is (not raised) and (h.detail if raised else True)  # health says what check() would
    if cls.needs_key:
        assert not h.configured and f"{cls.env_group}__{cls.name.upper()}_API_KEY" in h.detail
        assert cls(api_key="k").health().configured


def test_a_missing_key_raises_the_providers_own_error_type_with_the_same_wording():
    class NeedsKey(SearchProvider):
        name, needs_key = "demo", True

    with pytest.raises(SearchError, match="WEB_SEARCH__DEMO_API_KEY"):
        NeedsKey().check()

    class MapsNeedsKey(MapsProvider):
        name, needs_key = "demo", True

    with pytest.raises(MapsError, match="MAPS__DEMO_API_KEY"):
        MapsNeedsKey().check()


def test_http_errors_are_described_the_same_way_for_every_family():
    p = SearchProvider()
    p.name = "x"
    req = httpx.Request("GET", "http://example.invalid/secret?key=abc")
    status = httpx.HTTPStatusError("boom", request=req, response=httpx.Response(503, request=req))
    assert p.describe_http_error(status) == "The 'x' search provider answered HTTP 503."
    msg = p.describe_http_error(httpx.ConnectError("no route", request=req))
    assert "could not be reached (ConnectError)" in msg and "secret" not in msg and "abc" not in msg


async def test_the_admin_route_lists_the_active_providers_without_keys():
    from types import SimpleNamespace

    from pai.api.routes.admin import service_providers

    ctx = SimpleNamespace(
        web_search=SimpleNamespace(provider=SEARCH_PROVIDERS["brave"](api_key="SECRET-KEY")),
        maps=SimpleNamespace(provider=MAP_PROVIDERS["osm"]()),
    )
    out = await service_providers(admin_id="a", context=ctx)
    assert [(p["family"], p["provider"], p["configured"]) for p in out["providers"]] == [
        ("web_search", "brave", True),
        ("maps", "osm", True),
    ]
    assert "SECRET-KEY" not in str(out)

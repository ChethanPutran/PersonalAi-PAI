"""maps with ``provider: auto`` (PAI-BIP-010): failover, place ids routed to their issuer, one provider per operation.
Every provider talks to a fake transport; nothing leaves the machine."""

import httpx
import pytest

from pai.common.provider import ProviderFailure, ReadinessState
from pai.config.models.maps import MapsConfig
from pai.maps.geo import MapsError
from pai.maps.providers import osm as osm_mod
from pai.maps.service import MapsService


@pytest.fixture(autouse=True)
def _no_rate_wait(monkeypatch):
    async def _now():
        return None

    monkeypatch.setattr(osm_mod._nominatim_gate, "wait", _now)


KEY = type("S", (), {"maps_google_api_key": "GOOGLE-SECRET"})()
NOM = {
    "lat": "48.85",
    "lon": "2.29",
    "osm_type": "node",
    "osm_id": 7,
    "display_name": "Tour Eiffel, Paris",
    "name": "Tour Eiffel",
}
GEO = {
    "status": "OK",
    "results": [
        {
            "formatted_address": "Paris",
            "place_id": "ChIJLU7jZClu5kcR4PcOOO6p3I0",
            "types": ["locality"],
            "geometry": {"location": {"lat": 48.86, "lng": 2.35}},
        }
    ],
}
OSRM = {"code": "Ok", "routes": [{"distance": 1000.0, "duration": 120.0, "legs": [{"steps": []}]}]}
#: a Places API (New) place, as place details return it
GPLACE = {
    "id": "ChIJLU7jZClu5kcR4PcOOO6p3I0",
    "displayName": {"text": "Paris"},
    "formattedAddress": "Paris, France",
    "location": {"latitude": 48.86, "longitude": 2.35},
    "types": ["locality"],
}


def transport(routes, seen=None):
    def handler(req: httpx.Request):
        if seen is not None:
            seen.append(str(req.url))
        for key, body in routes.items():
            if key in str(req.url):
                return body(req) if callable(body) else httpx.Response(200, json=body)
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def auto(google, osm, order=("google", "osm"), secrets=KEY, **cfg):
    s = MapsService(MapsConfig(provider="auto", auto_order=list(order), **cfg), secrets)
    s.providers["google"]._client = transport(google)
    s.providers["osm"]._client = transport(osm)
    return s


@pytest.mark.parametrize(
    "google_reply,kind",
    [
        (lambda r: httpx.Response(429), "rate_limited"),
        (lambda r: httpx.Response(503), "server_error"),
        (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)), "timeout"),
        ({"status": "OVER_QUERY_LIMIT"}, "rate_limited"),
    ],
)
async def test_a_provider_failure_fails_over_and_the_result_says_who_answered(google_reply, kind):
    s = auto({"geocode": google_reply}, {"/search": [NOM]})
    out = await s.geocode("eiffel tower")
    assert out["provider"] == "osm" and out["results"][0]["name"] == "Tour Eiffel"
    assert [(t["provider"], t["failure"]) for t in out["providers_tried"]] == [("google", kind)]
    assert "GOOGLE-SECRET" not in str(out)


async def test_a_bad_request_is_not_failed_over_to_spend_another_providers_quota():
    osm_calls = []
    s = auto(
        {"geocode": lambda r: httpx.Response(400)},
        {"/search": lambda r: (osm_calls.append(1), httpx.Response(200, json=[NOM]))[1]},
    )
    with pytest.raises(MapsError, match="HTTP 400") as e:
        await s.geocode("x")
    assert e.value.failure is ProviderFailure.BAD_REQUEST and osm_calls == []


async def test_nothing_found_is_an_answer_not_a_failure():
    osm_calls = []
    s = auto(
        {"geocode": {"status": "ZERO_RESULTS", "results": []}},
        {"/search": lambda r: (osm_calls.append(1), httpx.Response(200, json=[NOM]))[1]},
    )
    out = await s.geocode("nowhere at all")
    assert out["provider"] == "google" and out["results"] == [] and osm_calls == [] and "providers_tried" not in out


async def test_a_provider_without_a_key_is_skipped_without_a_call():
    seen = []
    s = MapsService(MapsConfig(provider="auto", auto_order=["google", "osm"]), None)
    s.providers["google"]._client = transport({"geocode": GEO}, seen)
    s.providers["osm"]._client = transport({"/search": [NOM]})
    out = await s.geocode("eiffel")
    assert out["provider"] == "osm" and seen == [] and "providers_tried" not in out


async def test_the_default_auto_order_is_free_providers_only():
    seen = []
    s = MapsService(MapsConfig(provider="auto"), KEY)  # a Google key is set, but google is not in the default order
    s.providers["google"]._client = transport({"geocode": GEO}, seen)
    s.providers["osm"]._client = transport({"/search": lambda r: httpx.Response(503)})
    with pytest.raises(MapsError, match="No maps provider could answer"):
        await s.geocode("eiffel")
    assert seen == [] and s.chain.order == ["osm"]


async def test_place_ids_carry_their_provider_and_details_go_back_to_it_without_failover():
    s = auto({"googleapis": lambda r: httpx.Response(503)}, {"/search": [NOM], "/lookup": [NOM]})
    found = await s.search_places("tour eiffel")
    pid = found["results"][0]["id"]
    assert pid == "osm:node/7"
    google_calls = []
    s.providers["google"]._client = transport(
        {"places.googleapis.com": lambda r: (google_calls.append(1), httpx.Response(200, json={}))[1]}
    )
    d = await s.place_details(pid)
    assert d["provider"] == "osm" and d["place"]["id"] == "osm:node/7" and google_calls == []
    assert (await s.place_details("node/7"))["provider"] == "osm"  # accepted without the prefix too
    s.providers["osm"]._client = transport({"/lookup": lambda r: httpx.Response(503)})
    with pytest.raises(MapsError, match="HTTP 503"):  # the issuer is down: it says so, no other provider is asked
        await s.place_details(pid)
    assert google_calls == []


async def test_an_unprefixed_google_id_goes_to_google():
    s = auto({"places.googleapis.com/v1/places/ChIJ": GPLACE}, {})
    d = await s.place_details("ChIJLU7jZClu5kcR4PcOOO6p3I0")
    assert d["provider"] == "google" and d["place"]["id"].startswith("google:")


async def test_directions_restart_on_one_provider_and_never_mix_geocode_and_route():
    google_seen, osm_seen = [], []
    s = MapsService(MapsConfig(provider="auto", auto_order=["google", "osm"]), KEY)
    # google geocodes fine but its directions call fails: the whole operation restarts on osm (osm geocode + osm route)
    s.providers["google"]._client = transport(
        {"geocode": GEO, "directions": lambda r: httpx.Response(500)}, google_seen
    )
    s.providers["osm"]._client = transport({"/search": [NOM], "/route/v1": OSRM}, osm_seen)
    d = await s.directions("eiffel tower", {"lat": 48.87, "lng": 2.3})
    assert d["provider"] == "osm" and d["origin"]["lat"] == 48.85  # the OSM geocode, not Google's 48.86
    assert any("/search" in u for u in osm_seen) and any("/route/v1" in u for u in osm_seen)
    assert d["providers_tried"][0]["provider"] == "google" and d["providers_tried"][0]["failure"] == "server_error"


async def test_repeated_failures_open_the_circuit_so_the_dead_provider_adds_no_latency():
    google_calls = []
    s = auto({"geocode": lambda r: (google_calls.append(1), httpx.Response(429))[1]}, {"/search": [NOM]})
    await s.geocode("a")
    await s.geocode("b")
    assert google_calls == [1]  # 429 opened google's circuit at once
    ready = {r.provider: r for r in s.readiness()}
    assert ready["google"].state is ReadinessState.COOLING_DOWN and ready["google"].last_failure_kind == "rate_limited"
    s.reconfigure(MapsConfig(provider="auto", auto_order=["google", "osm"]))
    assert {r.provider: r for r in s.readiness()}["google"].state is ReadinessState.READY  # a reload resets it


async def test_the_whole_chain_runs_in_a_provider_chain_span(monkeypatch):
    spans = []

    class Span:
        def __init__(self, name, attrs):
            self.name, self.attributes = name, dict(attrs)

        async def __aenter__(self):
            spans.append(self)
            return self

        async def __aexit__(self, *a):
            return False

        def set_attribute(self, k, v):
            self.attributes[k] = v

    class Tracer:
        def span(self, name, **attrs):
            return Span(name, attrs)

    monkeypatch.setattr("pai.common.provider.get_tracer", lambda: Tracer())
    s = auto({"geocode": lambda r: httpx.Response(503)}, {"/search": [NOM]})
    await s.geocode("x")
    (chain_span,) = [sp for sp in spans if sp.name == "provider.chain"]
    a = chain_span.attributes
    assert a["family"] == "maps" and a["operation"] == "geocode" and a["order"] == ["google", "osm"]
    assert a["answered_by"] == "osm" and a["tried"][0]["provider"] == "google" and "total_ms" in a


async def test_a_named_provider_behaves_as_before_no_chain_no_prefix_no_failover():
    s = MapsService(MapsConfig(provider="osm"), KEY)
    s.provider._client = transport({"/search": lambda r: httpx.Response(503)})
    google_seen = []
    s.providers["google"]._client = transport({"geocode": GEO}, google_seen)
    with pytest.raises(MapsError, match="HTTP 503"):
        await s.geocode("x")
    assert google_seen == [] and s.chain is None
    s.provider._client = transport({"/search": [NOM]})
    out = await s.geocode("x")
    assert out["results"][0]["id"] == "node/7" and "providers_tried" not in out
    assert s.reconfigure(MapsConfig(provider="google")) == "provider 'google'"
    assert s.reconfigure(MapsConfig(provider="auto", auto_order=["google", "osm"])) == "auto: google, osm"


def test_every_provider_has_readiness_built_without_a_call():
    s = MapsService(MapsConfig(provider="osm", nominatim_url="ftp://self-hosted"), None)
    ready = {r.provider: r for r in s.readiness()}
    assert set(ready) == {"osm", "google"}
    assert ready["google"].state is ReadinessState.MISSING_KEY and ready["google"].env_var == "MAPS__GOOGLE_API_KEY"
    assert ready["osm"].state is ReadinessState.INVALID_URL and "ftp" not in ready["osm"].detail
    assert "geocode" in ready["osm"].operations


async def test_a_probe_makes_one_geocode_and_never_touches_the_circuit():
    seen = []
    s = auto({"geocode": lambda r: (seen.append(str(r.url)), httpx.Response(503))[1]}, {"/search": [NOM]})
    r = await s.probe("google")
    assert (
        not r.ok
        and r.failure == "server_error"
        and len(seen) == 1
        and "Eiffel" in seen[0].replace("+", " ").replace("%20", " ")
    )
    assert {x.provider: x for x in s.readiness()}["google"].state is ReadinessState.READY

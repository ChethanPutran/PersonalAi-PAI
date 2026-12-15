import httpx
import pytest

from pai.config.models.maps import MAPS_PROVIDERS, MapsConfig
from pai.maps import geo
from pai.maps.geo import MapsError
from pai.maps.handlers import build_maps_capabilities as _raw_build_maps_capabilities
from pai.maps.plugin import MAPS_CAPABILITIES, MAPS_PLUGIN_ID, maps_plugin_info
from pai.maps.plugin import PLUGIN as _P_maps
from pai.maps.providers import PROVIDERS
from pai.maps.providers import osm as osm_mod
from pai.maps.service import MapsService, build_provider


def build_maps_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_maps.stamped(_raw_build_maps_capabilities(*a, **k))


@pytest.fixture(autouse=True)
def _no_rate_wait(monkeypatch):
    async def _now():
        return None

    monkeypatch.setattr(osm_mod._nominatim_gate, "wait", _now)


def client(routes):
    """routes: {substring of the URL: json | callable(request)}"""

    def handler(req: httpx.Request):
        for key, body in routes.items():
            if key in str(req.url):
                return body(req) if callable(body) else httpx.Response(200, json=body)
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def svc(routes, provider="osm", **cfg):
    s = MapsService(MapsConfig(provider=provider, **cfg), type("S", (), {"maps_google_api_key": "k"})())
    s.provider._client = client(routes)
    return s


NOM = {
    "lat": "12.9716",
    "lon": "77.5946",
    "osm_type": "node",
    "osm_id": 1,
    "display_name": "Bengaluru, Karnataka, India",
    "name": "Bengaluru",
    "type": "city",
}
NOM2 = {
    "lat": "13.0",
    "lon": "77.6",
    "osm_type": "way",
    "osm_id": 2,
    "display_name": "Cafe X, MG Road",
    "name": "Cafe X",
    "type": "cafe",
}
OSRM = {
    "code": "Ok",
    "routes": [
        {
            "distance": 12345.0,
            "duration": 1500.0,
            "legs": [
                {
                    "steps": [
                        {
                            "distance": 100,
                            "duration": 20,
                            "name": "MG Road",
                            "maneuver": {"type": "depart", "modifier": "north"},
                        },
                        {
                            "distance": 12245,
                            "duration": 1480,
                            "name": "Outer Ring Road",
                            "maneuver": {"type": "turn", "modifier": "left"},
                        },
                        {"distance": 0, "duration": 0, "name": "", "maneuver": {"type": "arrive"}},
                    ]
                }
            ],
        },
        {"distance": 15000.0, "duration": 1700.0, "legs": [{"steps": []}]},
    ],
}


def test_two_providers_match_the_config_enum_and_geo_math():
    assert set(PROVIDERS) == {p.value for p in MAPS_PROVIDERS}  # every real provider (auto is a mode, not one)
    assert geo.haversine_m(geo.point(0, 0), geo.point(0, 1)) == pytest.approx(111_195, rel=1e-3)
    assert geo.compass(geo.bearing_deg(geo.point(0, 0), geo.point(1, 0))) == "N"
    assert geo.check_mode("bike") == "cycling" and geo.human_duration(5400) == "1 h 30 min"
    for bad in ((91, 0), (0, 181), ("x", 1), (float("nan"), 0)):
        with pytest.raises(MapsError):
            geo.point(*bad)


@pytest.mark.asyncio
async def test_geocode_and_reverse_with_osm():
    s = svc({"/search": [NOM], "/reverse": NOM})
    r = await s.geocode("bengaluru")
    assert r["results"][0]["lat"] == 12.9716 and r["results"][0]["id"] == "node/1"
    rv = await s.reverse_geocode(12.97, 77.59)
    assert rv["place"]["name"] == "Bengaluru"
    with pytest.raises(MapsError, match="out of range"):
        await s.reverse_geocode(200, 0)
    assert (await svc({"/reverse": {"error": "Unable to geocode"}}).reverse_geocode(0, 0))["place"] is None


@pytest.mark.asyncio
async def test_directions_with_addresses_and_coordinates_and_alternatives():
    s = svc({"/search": [NOM], "/route/v1/driving/": OSRM})
    d = await s.directions("Bengaluru", {"lat": 13.0, "lng": 77.7})
    assert d["distance"] == "12.3 km" and d["duration"] == "25 min" and d["origin"]["address"].startswith("Bengaluru")
    assert d["summary"].startswith("12.3 km, about 25 min")  # one text field a note can reference
    assert (
        d["steps"][0]["instruction"] == "Head north onto MG Road"
        and d["steps"][1]["instruction"] == "Turn left onto Outer Ring Road"
    )
    assert (
        d["steps"][2]["instruction"].startswith("Arrive")
        and "live traffic" in d["traffic"]
        and d["map_link"].startswith("https://")
    )
    o = await s.route_options({"lat": 1, "lng": 1}, {"lat": 2, "lng": 2})
    assert [x["option"] for x in o["routes"]] == [1, 2] and "steps" not in o["routes"][0]
    with pytest.raises(MapsError, match="missing"):
        await s.directions("", {"lat": 1, "lng": 1})
    with pytest.raises(MapsError, match="Could not find"):
        await svc({"/search": []}).directions("nowhere", {"lat": 1, "lng": 1})
    with pytest.raises(MapsError, match="No driving route"):
        await svc({"/route/v1": {"code": "NoRoute", "routes": []}}).directions(
            {"lat": 1, "lng": 1}, {"lat": 2, "lng": 2}
        )


@pytest.mark.asyncio
async def test_walking_and_cycling_use_their_own_public_osrm_endpoint():
    seen = []
    s = svc({"/route/v1": lambda r: (seen.append(str(r.url)), httpx.Response(200, json=OSRM))[1]})
    await s.directions({"lat": 1, "lng": 1}, {"lat": 2, "lng": 2}, "walking")
    await s.directions({"lat": 1, "lng": 1}, {"lat": 2, "lng": 2}, "bike")
    assert "routed-foot" in seen[0] and "routed-bike" in seen[1]
    own = svc(
        {"/route/v1": lambda r: (seen.append(str(r.url)), httpx.Response(200, json=OSRM))[1]},
        osrm_url="http://my-osrm:5000",
    )
    await own.directions({"lat": 1, "lng": 1}, {"lat": 2, "lng": 2})
    assert seen[-1].startswith("http://my-osrm:5000/route/v1/driving/")


@pytest.mark.asyncio
async def test_eta_arrival_time_and_distance_modes():
    s = svc({"/route/v1": OSRM})
    e = await s.eta({"lat": 1, "lng": 1}, {"lat": 2, "lng": 2}, "driving", "2026-12-10T08:00")
    assert e["departure"].startswith("2026-12-10T08:00") and e["arrival"].startswith("2026-12-10T08:25")
    with pytest.raises(MapsError, match="departure"):
        await s.eta({"lat": 1, "lng": 1}, {"lat": 2, "lng": 2}, None, "tomorrow-ish")
    near = await s.distance({"lat": 0, "lng": 0}, {"lat": 0, "lng": 1})  # no network at all
    assert near["straight_line_m"] == 111195 and near["bearing"] == "E" and "rough_duration" in near
    road = await s.distance({"lat": 0, "lng": 0}, {"lat": 0, "lng": 1}, by_route=True)
    assert road["route_distance_m"] == 12345 and road["provider"] == "osm"


@pytest.mark.asyncio
async def test_nearby_uses_overpass_sorted_by_distance_and_never_injects():
    queries = []
    els = {
        "elements": [
            {"type": "node", "id": 5, "lat": 12.98, "lon": 77.6, "tags": {"name": "Far", "amenity": "cafe"}},
            {
                "type": "way",
                "id": 6,
                "center": {"lat": 12.9717, "lon": 77.5947},
                "tags": {"name": "Near", "amenity": "cafe", "opening_hours": "Mo-Su 08:00-20:00"},
            },
            {"type": "node", "id": 7, "lat": 12.97, "lon": 77.59, "tags": {"amenity": "cafe"}},
        ]
    }  # no name: dropped
    s = svc({"overpass": lambda r: (queries.append(r.content.decode()), httpx.Response(200, json=els))[1]})
    r = await s.search_nearby({"lat": 12.9716, "lng": 77.5946}, "Cafe", 500, 5)
    assert [p["name"] for p in r["results"]] == ["Near", "Far"] and r["results"][0]["opening_hours"].startswith("Mo-Su")
    assert "around%3A500" in queries[0] or "around:500" in queries[0]
    with pytest.raises(MapsError, match="plain word"):
        await s.search_nearby({"lat": 1, "lng": 1}, 'cafe"];out;(', 500)
    big = await s.search_nearby({"lat": 1, "lng": 1}, "cafe", 10**9)
    assert big["radius_m"] == 10_000  # capped by the admin setting


@pytest.mark.asyncio
async def test_search_places_biases_and_details_validates_id():
    s = svc({"/search": [NOM, NOM2], "/lookup": [{**NOM2, "extratags": {"opening_hours": "24/7", "phone": "+91 1"}}]})
    r = await s.search_places("cafe", near={"lat": 13.0, "lng": 77.6})
    assert r["results"][0]["name"] == "Cafe X" and "distance_m" in r["results"][0]
    d = await s.place_details("way/2")
    assert d["place"]["opening_hours"] == "24/7" and d["place"]["map_link"].startswith("https://www.openstreetmap.org")
    for bad in ("way/2;drop", "../x", "123"):
        with pytest.raises(MapsError, match="place id must look like"):
            await s.place_details(bad)
    with pytest.raises(MapsError, match="not found"):
        await svc({"/lookup": []}).place_details("node/9")


@pytest.mark.asyncio
async def test_google_provider_maps_its_replies_and_needs_a_key():
    geoj = {
        "status": "OK",
        "results": [
            {
                "formatted_address": "Delhi, India",
                "place_id": "P1",
                "types": ["locality"],
                "geometry": {"location": {"lat": 28.6, "lng": 77.2}},
            }
        ],
    }
    dirj = {
        "status": "OK",
        "routes": [
            {
                "summary": "NH48",
                "legs": [
                    {
                        "distance": {"value": 5000},
                        "duration": {"value": 600},
                        "steps": [
                            {
                                "html_instructions": "Turn <b>left</b> onto <b>Ring Rd</b>",
                                "distance": {"value": 5000},
                                "duration": {"value": 600},
                            }
                        ],
                    }
                ],
            }
        ],
    }
    near = {
        "status": "OK",
        "results": [
            {
                "name": "Chemist",
                "place_id": "P2",
                "vicinity": "Lane 1",
                "rating": 4.5,
                "geometry": {"location": {"lat": 28.601, "lng": 77.201}},
            }
        ],
    }
    s = svc(
        {
            "geocode": geoj,
            "directions": dirj,
            "nearbysearch": near,
            "details": {
                "status": "OK",
                "result": {
                    "name": "Chemist",
                    "place_id": "P2",
                    "geometry": {"location": {"lat": 1, "lng": 1}},
                    "website": "https://c.example",
                    "opening_hours": {"weekday_text": ["Mon: 9-5"]},
                },
            },
        },
        provider="google",
    )
    assert (await s.geocode("delhi"))["results"][0]["id"] == "P1"
    d = await s.directions("delhi", {"lat": 28.7, "lng": 77.3}, "cycling")
    assert d["steps"][0]["instruction"] == "Turn left onto Ring Rd" and d["via"] == "NH48" and d["duration"] == "10 min"
    n = await s.search_nearby({"lat": 28.6, "lng": 77.2}, "pharmacy")
    assert n["results"][0]["rating"] == 4.5 and (await s.place_details("P2"))["place"]["website"] == "https://c.example"
    with pytest.raises(MapsError, match="no API key"):
        await MapsService(MapsConfig(provider="google"), None).geocode("x")
    with pytest.raises(MapsError, match="REQUEST_DENIED"):
        await svc(
            {"geocode": {"status": "REQUEST_DENIED", "error_message": "secret detail"}}, provider="google"
        ).geocode("x")


@pytest.mark.asyncio
async def test_errors_are_plain_and_never_leak_the_key():
    s = svc({"geocode": lambda r: httpx.Response(500)}, provider="google")
    with pytest.raises(MapsError) as e:
        await s.geocode("x")
    assert "HTTP 500" in str(e.value) and "k" != str(e.value) and "key=" not in str(e.value)
    bad = svc({"/search": "not json"})
    bad.provider._client = client({"/search": lambda r: httpx.Response(200, text="<html>")})
    with pytest.raises(MapsError, match="could not be read"):
        await bad.geocode("x")


def test_reconfigure_swaps_the_provider_and_a_bad_config_changes_nothing():
    s = MapsService(MapsConfig())
    assert s.provider.name == "osm"
    assert "google" in s.reconfigure(MapsConfig(provider="google")) and s.provider.name == "google"
    assert build_provider(MapsConfig(osrm_url="http://x"), None).urls == {"osrm": "http://x"}


@pytest.mark.asyncio
async def test_capabilities_match_the_plugin_and_are_user_gated_builtins():
    caps = build_maps_capabilities(svc({"/search": [NOM], "/route/v1": OSRM}))
    assert tuple(c.id for c in caps) == MAPS_CAPABILITIES == tuple(maps_plugin_info().capabilities)
    assert all(c.plugin_id == MAPS_PLUGIN_ID and c.requires_user_enable and not c.requires_confirmation for c in caps)
    assert maps_plugin_info().builtin
    h = {c.id: c.handler for c in caps}
    out = await h["maps.get_directions"]({"origin": "x", "destination": {"lat": 1, "lng": 2}}, user_id="u1")
    assert out["distance_m"] == 12345
    view = await h["maps.get_static_map"]({"location": {"lat": 1, "lng": 2}, "zoom": 99}, user_id="u1")
    assert view["zoom"] == 19 and "mlat=1.000000" in view["map_link"]


@pytest.mark.asyncio
async def test_every_maps_capability_returns_what_its_declared_output_says():
    """Output shapes are promises the planner relies on: run each handler against the mocked provider and validate."""
    import jsonschema

    els = {
        "elements": [{"type": "node", "id": 5, "lat": 12.98, "lon": 77.6, "tags": {"name": "Far", "amenity": "cafe"}}]
    }
    s = svc(
        {
            "/search": [NOM, NOM2],
            "/reverse": NOM,
            "/lookup": [{**NOM2, "extratags": {"phone": "+91 1"}}],
            "/route/v1": OSRM,
            "overpass": lambda r: httpx.Response(200, json=els),
        }
    )
    caps = {c.id: c for c in build_maps_capabilities(s)}
    a, b = {"lat": 12.9716, "lng": 77.5946}, {"lat": 13.0, "lng": 77.6}
    calls = {
        "maps.geocode": {"address": "bengaluru"},
        "maps.reverse_geocode": a,
        "maps.search_places": {"query": "cafe", "near": a},
        "maps.search_nearby": {"location": a, "category": "cafe"},
        "maps.get_place_details": {"place_id": "way/2"},
        "maps.get_directions": {"origin": a, "destination": b},
        "maps.get_route_options": {"origin": a, "destination": b},
        "maps.calculate_eta": {"origin": a, "destination": b},
        "maps.calculate_distance": {"origin": a, "destination": b},
        "maps.get_static_map": {"location": a},
    }
    assert set(calls) == set(caps)
    for cap_id, params in calls.items():
        out = await caps[cap_id].handler(params, user_id="u1")
        assert caps[cap_id].output is not None, cap_id
        jsonschema.validate(out, caps[cap_id].output)
    by_route = await caps["maps.calculate_distance"].handler(
        {"origin": a, "destination": b, "by_route": True}, user_id="u1"
    )
    jsonschema.validate(by_route, caps["maps.calculate_distance"].output)

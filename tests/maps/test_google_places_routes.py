"""The Google maps provider on Places API (New) and the Routes API: what it sends, how replies map, and how Google's
error codes become failure kinds. Every call goes to an ``httpx.MockTransport``; nothing leaves the machine."""

import json

import httpx
import pytest

from pai.common.provider import ProviderFailure
from pai.maps.geo import MapsError, point
from pai.maps.providers.google import MAX_RADIUS_M, Google

KEY = "GOOGLE-SECRET"


def provider(handler, seen=None):
    def wrapped(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(req)
        return handler(req)

    return Google(api_key=KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(wrapped)))


def ok(body):
    return lambda req: httpx.Response(200, json=body)


def rpc_error(code, status, reason=None):
    err = {"error": {"code": code, "message": "x", "status": status}}
    if reason:
        err["error"]["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    return lambda req: httpx.Response(code, json=err)


def place(pid="ChIJplace000001", lat=12.97, lng=77.59, name="Cafe X", ptype="cafe"):
    return {
        "id": pid,
        "displayName": {"text": name, "languageCode": "en"},
        "formattedAddress": f"{name}, MG Road",
        "location": {"latitude": lat, "longitude": lng},
        "types": [ptype, "food"],
        "primaryType": ptype,
    }


async def test_text_search_sends_the_key_and_field_mask_as_headers_and_biases_to_the_circle():
    seen = []
    p = provider(ok({"places": [place()]}), seen)
    (found,) = await p.call("search", "cafe x", 3, point(12.9, 77.5), 80_000)
    req = seen[0]
    body = json.loads(req.content)
    assert str(req.url) == "https://places.googleapis.com/v1/places:searchText" and req.method == "POST"
    assert req.headers["x-goog-api-key"] == KEY and KEY not in str(req.url)
    assert req.headers["x-goog-fieldmask"].startswith("places.id,places.displayName")
    assert "rating" not in req.headers["x-goog-fieldmask"]  # searches ask only for the cheaper fields
    assert body["textQuery"] == "cafe x" and body["pageSize"] == 3 and body["languageCode"] == "en"
    assert body["locationBias"]["circle"]["radius"] == MAX_RADIUS_M  # 80 km capped at the API's 50 km
    assert (found.name, found.id, found.category, found.address) == (
        "Cafe X",
        "ChIJplace000001",
        "cafe",
        "Cafe X, MG Road",
    )
    assert found.point.lat == 12.97 and found.distance_m is not None


async def test_an_empty_reply_is_no_results():
    assert await provider(ok({})).call("search", "nothing", 3, None, None) == []


async def test_a_known_category_uses_nearby_search_by_type_and_distance():
    seen = []
    far = place("ChIJfar0000001", lat=13.5, lng=77.59)  # ~59 km away: outside the circle, dropped
    p = provider(ok({"places": [far, place()]}), seen)
    found = await p.call("nearby", point(12.97, 77.59), 1000, "fuel", 5)
    body = json.loads(seen[0].content)
    assert str(seen[0].url).endswith("places:searchNearby")
    assert body["includedTypes"] == ["gas_station"] and body["rankPreference"] == "DISTANCE"
    assert body["locationRestriction"]["circle"]["radius"] == 1000.0 and body["maxResultCount"] == 5
    assert [f.id for f in found] == ["ChIJplace000001"]


async def test_another_category_is_a_text_search_cut_to_the_circle():
    seen = []
    p = provider(ok({"places": [place("ChIJfar0000001", lat=13.5), place()]}), seen)
    found = await p.call("nearby", point(12.97, 77.59), 2000, "momo stall", 5)
    body = json.loads(seen[0].content)
    assert str(seen[0].url).endswith("places:searchText") and body["textQuery"] == "momo stall"
    assert [f.id for f in found] == ["ChIJplace000001"]


async def test_details_ask_for_contact_fields_and_a_missing_place_is_none():
    seen = []
    full = {
        **place(),
        "nationalPhoneNumber": "080 1234",
        "websiteUri": "https://cafe.example",
        "regularOpeningHours": {"weekdayDescriptions": ["Monday: 9 AM – 5 PM", "Tuesday: Closed"]},
        "rating": 4.2,
        "userRatingCount": 31,
    }
    p = provider(ok(full), seen)
    d = await p.call("details", "ChIJplace000001")
    req = seen[0]
    assert str(req.url).startswith("https://places.googleapis.com/v1/places/ChIJplace000001")
    assert "nationalPhoneNumber" in req.headers["x-goog-fieldmask"] and "places." not in req.headers["x-goog-fieldmask"]
    assert d.extra["phone"] == "080 1234" and d.extra["opening_hours"] == "Monday: 9 AM – 5 PM; Tuesday: Closed"
    assert d.extra["rating"] == 4.2 and d.extra["website"] == "https://cafe.example"
    assert await provider(rpc_error(404, "NOT_FOUND")).call("details", "ChIJmissing0001") is None
    assert await provider(rpc_error(400, "INVALID_ARGUMENT")).call("details", "ChIJbadshape01") is None
    assert await provider(ok(full)).call("details", "not an id!") is None


async def test_routes_send_lat_lng_waypoints_and_map_durations():
    seen = []
    reply = {
        "routes": [
            {
                "distanceMeters": 1200,
                "duration": "305.5s",
                "description": "Ring Rd",
                "legs": [
                    {
                        "steps": [
                            {
                                "distanceMeters": 1200,
                                "staticDuration": "300s",
                                "navigationInstruction": {"instructions": "Head north"},
                            },
                            {"distanceMeters": 0},
                        ]
                    }
                ],
            },
            {"distanceMeters": 1500, "duration": "400s", "legs": []},
        ]
    }
    p = provider(ok(reply), seen)
    routes = await p.call("route", point(1, 2), point(3, 4), "walking", True)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://routes.googleapis.com/directions/v2:computeRoutes"
    assert body["origin"] == {"location": {"latLng": {"latitude": 1.0, "longitude": 2.0}}}
    assert body["travelMode"] == "WALK" and body["computeAlternativeRoutes"] is True and "routingPreference" not in body
    assert "routes.legs.steps.navigationInstruction" in seen[0].headers["x-goog-fieldmask"]
    assert [(r.distance_m, r.duration_s, r.summary) for r in routes] == [
        (1200.0, 305.5, "Ring Rd"),
        (1500.0, 400.0, ""),
    ]
    assert [(s.instruction, s.duration_s) for s in routes[0].steps] == [("Head north", 300.0), ("", 0.0)]
    assert await provider(ok({})).call("route", point(1, 2), point(3, 4), "driving", False) == []
    assert json.loads(seen[0].content)["travelMode"] == "WALK"


@pytest.mark.parametrize(
    "reply,failure,text",
    [
        (rpc_error(400, "INVALID_ARGUMENT", "API_KEY_INVALID"), ProviderFailure.AUTH, "API_KEY_INVALID"),
        (rpc_error(403, "PERMISSION_DENIED", "SERVICE_DISABLED"), ProviderFailure.AUTH, "Places API (New) is enabled"),
        (rpc_error(403, "PERMISSION_DENIED"), ProviderFailure.AUTH, "PERMISSION_DENIED"),
        (rpc_error(429, "RESOURCE_EXHAUSTED"), ProviderFailure.RATE_LIMITED, "quota"),
        (rpc_error(400, "INVALID_ARGUMENT"), ProviderFailure.BAD_REQUEST, "HTTP 400"),
        (lambda r: httpx.Response(503, text="down"), ProviderFailure.SERVER_ERROR, "HTTP 503"),
    ],
)
async def test_google_error_codes_become_failure_kinds(reply, failure, text):
    with pytest.raises(MapsError) as e:
        await provider(reply).call("search", "q", 1, None, None)
    assert e.value.failure is failure and text in str(e.value) and KEY not in str(e.value)


async def test_a_refused_key_on_routes_names_the_routes_api():
    with pytest.raises(MapsError, match="Routes API is enabled") as e:
        await provider(rpc_error(403, "PERMISSION_DENIED", "SERVICE_DISABLED")).call(
            "route", point(1, 2), point(3, 4), "driving", False
        )
    assert e.value.fails_over

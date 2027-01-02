# Maps built-in plugin

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-002 |
| Title | Maps: geocoding, places, routes and distances |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/maps` 12 tests passed 2026-12-11 (offline) |
| Created / Updated | 2026-12-11 / 2026-12-16 |
| Version | 1.3 |
| Related | [provider_auto_failover](provider_auto_failover.md) (PAI-BIP-010), [provider_contract](provider_contract.md), [web_search](web_search.md), [builtin_switching_and_text](builtin_switching_and_text.md) |
| Implementation references | `src/pai/maps/` (`plugin.py`, `service.py`, `geo.py`, `providers/base.py`, `providers/osm.py`, `providers/google.py`), `src/pai/config/models/maps.py` |

## 2. Problem

Answer "where is / how far / how long / what is near" questions from the backend, with two interchangeable providers, without ever
reading a device's location.

## 3. Current implementation

**Capabilities** (ten, `plugin.py:13-14`): `maps.geocode`, `reverse_geocode`, `search_places`, `search_nearby`, `get_place_details`,
`get_directions`, `get_route_options`, `calculate_eta`, `calculate_distance`, `get_static_map`. None asks for confirmation (they call
a map service with text the user supplied). Per-user switch, off by default ([builtin_switching_and_text](builtin_switching_and_text.md)).

**Positions**: every place argument is either `{lat, lng}` (also `latitude/longitude/lon`) or text. Text is geocoded and the FIRST
match is used and reported back as `address` (`service.py:resolve`). **No device GPS is read anywhere**: the plugin info says so
(`plugin.py:20-22`) and `src/pai/maps` imports no device, location or permission code. "Near me" therefore needs coordinates or an
address from the caller.

**Providers** (`providers/`): `MapsProvider(ServiceProvider)` with an operation set `caps` (`geocode, reverse, search, nearby,
details, route`) dispatched by name through `call()`.
- `osm` (default, no key): Nominatim (geocode/search/details, 1 request per 1.1 s enforced by an in-process `_Gate`), Overpass
  (nearby; category must be a known word or `[a-z0-9_]{1,40}`, so nothing is injected into the query), OSRM (routes; separate public
  hosts for driving, walking, cycling). `nominatim_url`, `overpass_url`, `osrm_url` point at self-hosted servers.
- `google` (`MAPS__GOOGLE_API_KEY`; the key's Cloud project needs **Geocoding API**, **Places API (New)** and **Routes API**):
  - geocode / reverse: Geocoding API (`maps.googleapis.com/maps/api/geocode/json`, key as the `key` query parameter);
  - place search: Places (New) Text Search (`POST places.googleapis.com/v1/places:searchText`, `locationBias` circle capped at
    50 km); nearby: Nearby Search (New) by type (`includedTypes`, `rankPreference: DISTANCE`, circle restriction) for the
    categories in `_NEARBY_TYPE`, any other category a text search biased to the circle and cut to it (Nearby takes no
    keyword); details: `GET places.googleapis.com/v1/places/{id}` (404 or an unparsable id = not found);
  - routes: Routes API `computeRoutes` (lat/lng waypoints, `travelMode` DRIVE / WALK / BICYCLE, no `routingPreference`, so
    typical times as before; durations parsed from `"123s"`).
  The new APIs take the key in the `X-Goog-Api-Key` header and need a field mask: searches ask only for the basic place fields
  (cheaper tier), details add phone, website, opening hours and rating. Google error codes map to failure kinds in
  `Google.http_error`: `API_KEY_INVALID` (HTTP 400 there), `SERVICE_DISABLED`, `PERMISSION_DENIED` = `auth` (message names
  the API to enable), `RESOURCE_EXHAUSTED` = `rate_limited`. Traces record only the host.

**Service** (`MapsService`): `reconfigure` swaps the provider (live reload group `maps`); `limit` clamped to `max_results`, radius
clamped to 50 m ... `max_radius_m` (default 10 000). Distances and bearings are computed in code (`geo.py`: haversine, bearing,
compass); a straight-line `calculate_distance` gives a rough duration from fixed speeds (driving 40, cycling 15, walking 5 km/h).
Travel times are "typical, no live traffic" and say so. `get_static_map` returns an OpenStreetMap link, no image. Directions cap
steps at 80. `calculate_eta` takes the server's configured timezone for naive departure times.

**Auto mode** (PAI-BIP-010, `maps.provider: auto`): every provider is built (readiness for the admin); the operations run
through a `ProviderChain` over `maps.auto_order` (null = `[osm]`, the free default; `auto_cooldown_seconds` 120). A provider
failure (429, 5xx, timeout, unreachable, key refused, unreadable reply, operation not offered) fails over to the next READY
provider; "not found" and a bad request do not. Results name `provider` and, after a failover, `providers_tried`. In auto,
place ids are `osm:node/1` / `google:ChIJ...`; `get_place_details` takes them with or without the prefix and always asks the
issuer (no failover). Trips geocode and route on ONE provider (restarted on the next when any step fails). A named provider
behaves as before. Details: [provider_auto_failover](provider_auto_failover.md) section 10.

Place names, addresses and step text are untrusted map data: every result carries a note saying so.

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/maps -q -p no:cacheprovider`: 12 passed (part of the 111 in the module README).
Output shapes are validated against the real service in `tests/maps/test_maps.py` (plugin.py comment at `_EXTRA_OUTPUTS`).

## 5. Known limitations

- The OSM public servers are rate limited and for light use only; the Nominatim gate is per process, not shared across workers.
- The Google key travels in the URL query for the Geocoding API only (that API has no header form); only the host is traced.
- Google search results no longer carry `rating` / `open_now` (Enterprise-tier fields); details still do.
- First geocoding match wins silently for ambiguous names (it is reported back, not asked about).
- No place-detail fields beyond what each provider returns (opening hours/phone only "when known").
- Not run against live services.
- Auto-mode circuits are per process (each backend process learns a provider is down on its own).

## 6. Tests

`tests/maps/test_maps_auto.py` (16): auto mode failover per failure kind, no failover on 400 or an empty answer, keyless provider skipped, free default order, place ids routed to their issuer, directions on one provider, circuit, `provider.chain` span, named mode unchanged, readiness, probe.

`tests/maps/test_google_places_routes.py` (13): Places (New) and Routes requests (headers, field masks, key never in a URL, circle cap, nearby by type vs text fallback cut to the circle), reply mapping, empty replies, details not found, Google error codes to failure kinds.

`tests/maps/test_maps.py` (12): enum/geometry, OSM geocode and reverse, directions with addresses/coordinates/alternatives, walking and cycling endpoints, ETA, Overpass nearby never injects, place search and details id validation, Google mapping and key needed, errors never leak the key, reconfigure, user-gated built-ins, output shapes.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-15 | 1.1 | `provider: auto`, readiness, provider-prefixed place ids | PAI-BIP-010 |
| 2026-12-15 | 1.2 | Every parameter described, `reverse_geocode` description lengthened; the `{lat, lng}`-or-text place parameters and the nullable `reverse_geocode` `place` recorded as manifest exceptions | ISS-0352 |
| 2027-01-02 | 1.4 | Shop, mall and cinema categories with the words a model writes for them; an unknown category that finds nothing is an error, not "none nearby"; place results carry no safety `note` (a script printed it as a place's details) | ISS-0567, ISS-0568 |
| 2026-12-16 | 1.3 | Google provider moved from the legacy Places and Directions APIs to Places API (New) and the Routes API | ISS-0360 |

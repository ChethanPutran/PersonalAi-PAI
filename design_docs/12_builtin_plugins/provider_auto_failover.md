# Provider Auto Mode: Readiness Checks and Failover Between Providers

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-010 |
| Title | An `auto` provider setting for built-in families with several providers: check which providers are configured, try them in order, and fail over when one fails for a provider reason |
| Module | [12 Built-in plugins](README.md) |
| Status | Draft (for owner review) |
| Implementation status | Not started |
| Created / Updated | 2026-12-15 / 2026-12-15 |
| Version | 0.1 |
| Related | [provider_contract](provider_contract.md) (PAI-BIP-007, `ServiceProvider`), [web_search](web_search.md) (PAI-BIP-001), [maps](maps.md), [builtin_layout](builtin_layout.md) (PAI-BIP-009), settings editor and reload (CLAUDE.md "Settings editor and reload") |
| Implementation references (where it lands) | `src/pai/common/provider.py` (new `ProviderChain`, `Readiness`, failure kinds), `src/pai/maps/service.py` and `maps/providers/`, `src/pai/websearch/service.py` and `websearch/providers/`, `src/pai/config/models/maps.py`, `config/models/web_search*.py` (provider enums gain `auto`, new `auto_order`), `src/pai/config/reload.py` (maps and web_search groups), `src/pai/api/routes/admin.py` (`GET /admin/providers`), admin Settings and Resources views |

## 2. Problem Statement

Two built-in families have several interchangeable providers behind one setting:

| Family | Setting | Providers | What a provider needs |
|---|---|---|---|
| `maps` | `maps.provider` | `osm` (Nominatim + Overpass + OSRM), `google` | osm: nothing, or self-hosted `nominatim_url` / `overpass_url` / `osrm_url`; google: `MAPS__GOOGLE_API_KEY` |
| `web_search` | `web_search.provider` | `duckduckgo`, `searxng`, `brave`, `tavily`, `serper`, `serpapi` | duckduckgo: nothing; searxng: `searxng_url`; the others an API key `WEB_SEARCH__<NAME>_API_KEY` |

Today exactly ONE provider is active (`build_provider` in each service). When it fails, the request fails:

- the public OSM servers are rate limited (HTTP 429) and sometimes slow; a working Google key configured next to them is never used;
- DuckDuckGo blocks automated clients from time to time; a configured Brave or Tavily key is not tried;
- a provider can also be unable to do an operation at all (a search provider without `news` or `places` in `kinds`; a maps provider missing an operation in `caps`), and the request fails although another configured provider could answer it.

And nothing tells the admin which providers would actually work: `GET /admin/providers` reports only the ACTIVE provider's `health()` (key present or not), not the others, and never whether a configured URL or key is usable.

## 3. Goals and Non-Goals

### Goals

- G1. A family's provider setting accepts `auto`: the family uses an ordered list of providers (`auto_order`) and fails over to the next READY provider when one fails for a provider reason.
- G2. Readiness of EVERY provider of a family is known and shown: configuration checked from settings and `.env` (key present, URL set and well-formed) without calling the service; an optional live probe the admin starts on purpose.
- G3. Failover never changes the meaning of a request: only provider failures fail over (unreachable, timeout, 5xx, 429, quota, missing key, unreadable reply, operation not supported); a valid answer ("no results", "place not found") is returned as is.
- G4. Results that carry a provider-specific id (a maps `place_id`) are handled by the provider that issued it.
- G5. Visible: every result says which provider answered and which were tried; traces record it; repeated failures of one provider stop it being tried for a while (circuit breaker), so a dead provider does not add latency to every request.
- G6. Applies to the running server through the existing reload (both families are already live groups).

### Non-Goals

- Families whose providers are not `ServiceProvider`s yet: generation, OCR, voice (STT/TTS) and the LLM router. They can adopt the chain later (section 9); the LLM router has its own routing.
- Merging or ranking results from several providers (no fan-out to all providers; one answers).
- Choosing providers per user. `auto` is a server setting, like the provider setting is today.
- Spending money silently: a paid provider is used in `auto` only if the admin put it in `auto_order` (section 5).

## 4. Design

### 4.1 Settings

Each family's provider enum gains `auto`; two fields are added (both reloadable, part of the existing `maps` / `web_search` live groups):

```yaml
maps:
  provider: auto                 # osm | google | auto
  auto_order: [google, osm]      # tried in this order; only READY providers are used
  auto_cooldown_seconds: 120     # how long a provider that keeps failing is skipped
web_search:
  provider: auto
  auto_order: [brave, tavily, duckduckgo]
  auto_cooldown_seconds: 120
```

Validation (with the real `Config` model, as every Settings edit): `auto_order` names only providers of that family, no duplicates, at least one entry; with `provider: auto` and an empty or unset `auto_order` the default order is the family's free providers first, in a fixed order (`osm`; `duckduckgo`, `searxng`) and NO paid provider. With a named provider (not `auto`) behaviour is exactly as today: `auto_order` is ignored.

### 4.2 Readiness (configuration check, no call)

`ServiceProvider.readiness() -> Readiness` extends today's `health()`:

```python
class ReadinessState(StrEnum):
    READY = "ready"                    # everything it needs is configured
    MISSING_KEY = "missing_key"        # names the .env variable to set (never its value)
    MISSING_URL = "missing_url"        # e.g. searxng without searxng_url
    INVALID_URL = "invalid_url"        # set but not an http(s) URL / blocked by the SSRF rules where they apply
    UNSUPPORTED = "unsupported"        # cannot do this operation at all (caps / kinds)
    COOLING_DOWN = "cooling_down"      # circuit open after repeated failures (4.4); until <time>

class Readiness(BaseModel):
    provider: str
    family: str
    state: ReadinessState
    needs_key: bool
    env_var: str | None                # e.g. "MAPS__GOOGLE_API_KEY" when the key is what is missing
    operations: list[str]              # what it can do (maps caps / search kinds)
    detail: str                        # plain, safe to show: no key, no full URL with credentials
    last_failure: str | None = None    # safe ProviderError message of the last failure, if any
```

Every provider of a family is BUILT (cheap: no network) so its readiness can be read, whether or not it is in `auto_order`. A provider that is not ready is skipped by the chain and shown as such; `auto` with no ready provider at all is a Settings validation WARNING (saved, but the admin is told every request will fail until a key or URL is set), and each request then fails with the readiness details of every provider in the order.

### 4.3 Optional live probe (admin action)

`POST /admin/providers/{family}/{provider}/probe` (admin only) makes ONE minimal real call (maps: geocode a fixed public place name; search: a fixed neutral query, `limit=1`) and returns `ok` / the `ProviderError` message and the latency. It is never run automatically (a probe spends quota and sends a query to an outside service), is rate limited per provider (one per minute), is audited, and its result is shown next to the configuration readiness with its time. A failed probe does NOT change readiness: only real request failures open the circuit (4.4), so one bad probe cannot take a provider out.

### 4.4 The chain and when it fails over

`ProviderChain` (in `pai/common/provider.py`) wraps the family's providers for `auto`; the services (`MapsService`, `WebSearchService`) call `chain.call(op, ...)` where they call `self.provider.call(...)` today. For each provider in `auto_order`:

1. skip it if not READY for this operation (missing key/URL, `op` not in its caps/kinds, circuit open);
2. call it with the family's timeout;
3. on success return the result, tagged with the provider name;
4. on a FAILOVER error, record it and go to the next provider; on any other error, stop and return that error.

Failure kinds (`ProviderFailure`, carried on `ProviderError`, set where the error is raised today: `describe_http_error`, `check()`, the "cannot do" and "could not be read" paths):

| Kind | Examples | Fails over |
|---|---|---|
| `unreachable` | connection error, DNS | yes |
| `timeout` | read/connect timeout | yes |
| `server_error` | HTTP 5xx | yes |
| `rate_limited` | HTTP 429, quota exhausted message | yes (and opens the circuit at once for `auto_cooldown_seconds`) |
| `auth` | HTTP 401/403: key wrong or revoked | yes (and opens the circuit; readiness shows "key rejected") |
| `not_configured` | missing key/URL (normally skipped before the call) | yes |
| `unsupported` | operation not offered | yes |
| `bad_reply` | reply could not be parsed | yes |
| `bad_request` | HTTP 400 / 404 / 422 for THIS input | no: the input is the problem, another provider would only spend quota |
| (none) | a valid empty answer: no results, place not found | no: returned as the answer |

Bounds: at most `len(auto_order)` attempts and a total time budget of `2 x timeout_seconds` per operation; when the budget is spent the remaining providers are not tried and the error lists what was tried. The circuit breaker per provider opens after 3 failover errors in 60 s (or at once on `rate_limited` / `auth`), stays open for `auto_cooldown_seconds`, then lets ONE request through (half-open); state is in memory per server process and reset by a reload.

### 4.5 Provider-specific ids and multi-step operations

- Results that carry an id only their provider understands are tagged with the provider (`maps.search_places` results already carry `provider`; the `place_id` gains a provider prefix internally, e.g. `osm:node/123`, `google:ChIJ...`, accepted without prefix for compatibility). `maps.get_place_details(place_id)` goes to the provider that issued the id, even in `auto`, and does not fail over (another provider cannot resolve that id); if that provider is down, the error says so.
- An operation that internally makes several provider calls (`maps.get_directions` geocoding an address then routing) uses ONE provider for the whole operation: if any part fails over, the whole operation restarts on the next provider, so a route is never computed from another provider's geocode with different coordinates.
- `web.search` results carry `provider` per result set (already the case for the active provider).

### 4.6 What users, traces and the admin see

- Capability results: `provider` (who answered) and, when failover happened, `providers_tried: [{provider, failure}]` with safe messages. The reply may say "answered by OpenStreetMap after Google was unavailable"; it never shows a key or a raw URL.
- Traces: a `provider.chain` span per operation (`family`, `operation`, `order`, `tried`, `answered_by`, `skipped` with reasons, total ms) around the existing `maps.call` / search spans; the trace Overview (PAI-OBS-009) shows it under Tool calls.
- Admin Resources (Providers card) and `GET /admin/providers`: every provider of every family with readiness, circuit state, last failure, last probe; the active mode (`auto` with order, or the named provider). Settings shows `auto_order` as an ordered multi-select listing only the family's providers, each with its readiness badge.

## 5. Safety, Privacy and Cost

| Concern | Rule |
|---|---|
| A query going to a company the admin did not choose | Only providers listed in `auto_order` are ever called; the default order contains no paid provider; the admin's order is the consent. Maps already never reads device GPS: positions are what the caller gave, so failover sends the same data the first provider would have received |
| Cost | Paid providers are used only if listed; each call records the provider used so cost tracking per provider stays possible; failover is bounded (4.4) and `bad_request` never fails over, so one bad input cannot be sent to every paid provider |
| Keys | Readiness names the `.env` VARIABLE, never its value; probe results and failure messages are the existing safe `ProviderError` texts |
| URL readers / SSRF | Unchanged: URL fetches (`web.get_page_metadata`, `web.resolve_url`) go through `websearch/fetch.py` and are not providers; a self-hosted `searxng_url` / OSM URLs are configuration (admin), checked for scheme only |
| Untrusted data | Provider replies stay untrusted map/search data exactly as today (sanitized, boundary-wrapped downstream) |
| Rate-limit politeness | A 429 opens that provider's circuit at once, so `auto` does not keep hitting a public server that asked it to slow down |

## 6. Testing

- `tests/common/test_provider_chain.py`: order, skipping not-ready / unsupported / open-circuit providers, every failure kind (fails over or not), empty answer not failed over, attempt and time budget, circuit open/half-open/close, reload resets state.
- `tests/maps`: `auto` with fake providers: failover on 429/5xx/timeout, no failover on 400, `place_id` routed to its issuer and never failed over, directions restarted on one provider, `providers_tried` in results; named provider unchanged.
- `tests/websearch`: same for search, including a `kind` only some providers support (`places`, `videos`).
- `tests/config`: `auto_order` validation (unknown, duplicate, empty), default order free-only, warning when nothing is ready, reload applies.
- `tests/server`: `GET /admin/providers` lists every provider with readiness and never a key; the probe route is admin only, rate limited, audited, never automatic.
- No live calls in tests; a probe is exercised only with a fake transport.

## 7. Implementation Plan

| Phase | Content | Status |
|---|---|---|
| A | `Readiness` for every provider of maps and web_search; `GET /admin/providers` lists all of them; Settings shows readiness badges | Not Started |
| B | `ProviderChain`, failure kinds, `auto` + `auto_order` + cooldown settings, circuit breaker, results/trace tagging, `place_id` routing and single-provider multi-step operations | Not Started |
| C | Admin probe route and Resources card | Not Started |
| D (later) | Generation, OCR and voice providers adopt `ServiceProvider` and the chain (generation already chooses a provider per kind) | Not Started |

Phase A is useful alone (the admin sees which providers would work) and has no behaviour change. Builds after the current planner phases; it touches `maps` and `websearch` packages that PAI-BIP-009 also moves, so it is done after (or together with) that layout change.

## 8. Known Limitations

- Circuit state is per process and in memory: several backend processes each learn a provider is down on their own.
- Readiness from configuration cannot know a key is revoked or a quota used up until a real call (or a probe) fails.
- Results from different providers differ in coverage and wording; `auto` makes the answer depend on which provider was up.

## 9. Open Decisions (for the owner)

1. Should `auto` be allowed to use a paid provider only AFTER the free ones (cost first), or in the admin's order (quality first)? This draft uses the admin's order, with a free-only default.
2. Should an empty answer ("no results") fail over to the next provider? This draft says no (it is a valid answer and failing over spends quota); a per-family switch could allow it for search.
3. Should users be told in the reply when a fallback provider answered, or only the trace and admin?

## 10. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-15 | Draft: auto mode, readiness, failover rules, circuit breaker, provider-specific ids |

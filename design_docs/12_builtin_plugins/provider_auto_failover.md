# Provider Auto Mode: Readiness Checks and Failover Between Providers

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-010 |
| Title | An `auto` provider setting for built-in families with several providers: check which providers are configured, try them in order, and fail over when one fails for a provider reason |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built, phases A to C and E) |
| Implementation status | Implemented 2026-12-15 (phases A, B, C; branch feat/plugins-provider-auto-mode) and 2026-12-16 (phase E: allowances and the weighted strategy, web search; branch feat/websearch-weighted-quota-routing). Phase D not started |
| Created / Updated | 2026-12-15 / 2026-12-22 |
| Version | 1.3 |
| Related | [provider_contract](provider_contract.md) (PAI-BIP-007, `ServiceProvider`), [web_search](web_search.md) (PAI-BIP-001), [maps](maps.md), [builtin_layout](builtin_layout.md) (PAI-BIP-009), settings editor and reload (CLAUDE.md "Settings editor and reload") |
| Implementation references (where it lands) | `packages/pai-providers/src/pai_providers/` (`chain.py` `ProviderChain`, `contract.py` `Readiness`, `errors.py` failure kinds, `quota.py` `QuotaLedger`, `settings.py` `AutoStrategy` / `ProviderQuota`, `probe.py`; PAI-BIP-011, formerly `src/pai/common/provider.py` and `provider_quota.py`), `src/pai/maps/service.py` and `maps/providers/`, `src/pai/websearch/service.py` and `websearch/providers/`, `src/pai/config/models/maps.py`, `config/models/web_search*.py` (provider enums gain `auto`, new `auto_order`), `src/pai/config/reload.py` (maps and web_search groups), `src/pai/api/routes/admin.py` (`GET /admin/providers`), admin Settings and Resources views |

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

`ProviderChain` (in `pai_providers/chain.py`, formerly `pai/common/provider.py`) wraps the family's providers for `auto`; the services (`MapsService`, `WebSearchService`) call `chain.call(op, ...)` where they call `self.provider.call(...)` today. For each provider in `auto_order`:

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
| A | `Readiness` for every provider of maps and web_search; `GET /admin/providers` lists all of them; Settings shows readiness badges | Implemented 2026-12-15 |
| B | `ProviderChain`, failure kinds, `auto` + `auto_order` + cooldown settings, circuit breaker, results/trace tagging, `place_id` routing and single-provider multi-step operations | Implemented 2026-12-15 |
| C | Admin probe route and Resources card | Implemented 2026-12-15 |
| D (later) | Generation, OCR and voice providers adopt `ServiceProvider` and the chain (generation already chooses a provider per kind) | Not Started |
| E | Provider allowances (`quotas`), usage counted per period and kept on disk, used-up providers skipped, `auto_strategy: weighted`; web search first (section 11) | Implemented 2026-12-16 |

Phase A is useful alone (the admin sees which providers would work) and has no behaviour change. Builds after the current planner phases; it touches `maps` and `websearch` packages that PAI-BIP-009 also moves, so it is done after (or together with) that layout change.

## 8. Known Limitations

- Circuit state is per process and in memory: several backend processes each learn a provider is down on their own.
- Readiness from configuration cannot know a key is revoked or a quota used up until a real call (or a probe) fails.
- Results from different providers differ in coverage and wording; `auto` makes the answer depend on which provider was up.
- Allowances (phase E) count PAI's own calls only, per process (one ledger file per family; several backend processes would each
  count their own share and overwrite the file). Use of the same key elsewhere is not seen: set `reserve`. A provider that
  answers 429/402 because its real allowance ran out earlier than the count says is handled by the circuit (cooldown), not
  marked used up. `maps` has no `quotas` setting yet (the chain supports it).

## 9. Decisions (were open in v0.1; the owner chose the draft's defaults, 2026-12-15)

1. Should `auto` be allowed to use a paid provider only AFTER the free ones (cost first), or in the admin's order (quality first)? **Decided:** the admin's order (quality first), with a free-only default.
2. Should an empty answer ("no results") fail over to the next provider? **Decided:** no; a valid empty answer is returned as is. No per-family switch was built.
3. Should users be told in the reply when a fallback provider answered, or only the trace and admin? **Decided:** the result and the trace name the provider that answered (`provider`, `providers_tried`), and the reply may mention it (no prompt change: the reply step sees the result).

## 10. As built (phases A to C, 2026-12-15)

**Contract** (`pai_providers` package, formerly `src/pai/common/provider.py`, see [provider_contract](provider_contract.md)):
- `ProviderFailure` (StrEnum): `unreachable`, `timeout`, `server_error`, `rate_limited`, `auth`, `not_configured`, `unsupported`,
  `bad_reply`, `bad_request`. `ProviderError(message, failure=...)`; `fails_over` is true for every kind but `bad_request`; an
  error with no kind (e.g. "Could not find 'x'", "That place was not found", input validation) is a request error and never
  fails over. `classify_http_error`: 429 and 402 = `rate_limited`, 401/403 = `auth`, 408 = `timeout`, 5xx = `server_error`, other
  4xx = `bad_request`; httpx timeouts = `timeout`, decoding errors = `bad_reply`, any other transport error = `unreachable`.
- Where kinds are set: `ServiceProvider.check()` (missing key: `not_configured`), `http_error()` (used by `MapsProvider._request`
  and `SearchProvider._search`), the "cannot do / cannot search" paths (`unsupported`), the "could not be read" paths
  (`bad_reply`), SearXNG without `searxng_url` (`not_configured`), Google status codes (`OVER_QUERY_LIMIT` /
  `OVER_DAILY_LIMIT` = `rate_limited`, `REQUEST_DENIED` = `auth`, `INVALID_REQUEST` / `MAX_*` = `bad_request`, `UNKNOWN_ERROR` =
  `server_error`, anything else `bad_reply`), OSRM codes (`Invalid*`, `NoSegment`, `TooBig` = `bad_request`, other non-Ok
  `bad_reply`), an OSM place id of the wrong shape (`bad_request`).
- `Readiness` (Pydantic, frozen) and `ReadinessState` as in 4.2, plus `last_failure_kind`, `circuit` (`CircuitState`: closed / open
  / half_open) and `cooling_until`. `ServiceProvider.readiness(operation=None)` checks the key, then `url_settings()` (OSM's
  three URLs, SearXNG's `searxng_url`, which is in `required_urls`) for an http(s) scheme, then the operation; details never
  contain a key value or a URL.
- `ProviderChain[P]`: `run(operation, fn, needs=...)` (fn is the WHOLE operation on one provider) and `run_on(name, ...)` (pinned,
  no failover). Bounds: each provider at most once per operation; budget `CHAIN_BUDGET_TIMEOUTS` (2) x `timeout_seconds`, each
  attempt cut by `asyncio.wait_for` at the remaining budget. Circuit: 3 circuit failures (`unreachable`, `timeout`,
  `server_error`, `rate_limited`, `auth`, `bad_reply`) within 60 s, or one `rate_limited` / `auth`, open it for
  `auto_cooldown_seconds`; then ONE half-open trial (concurrent requests keep skipping it); an answer (a result or a
  non-failover error) closes it. Configuration failures (`not_configured`, `unsupported`) never count. Span `provider.chain`
  (`family`, `operation`, `order`, `tried`, `skipped`, `answered_by`, `stopped_on`, `total_ms`; `pinned` for `run_on`).
- `auto_readiness_warning`, `ProviderProbes` (rate limit `PROBE_MIN_INTERVAL_SECONDS` = 60 per provider, last result per
  provider, in memory), `ProbeResult`, `ProbeRateLimitedError`.

**Settings** (`config/models/maps.py`, `web_search.py`, shared `config/models/provider_order.py`): `MapsProviderName.AUTO`,
`SearchProviderName.AUTO`; `auto_order: list[...] | None = None` (null = `MAPS_FREE_ORDER` = `[osm]`,
`SEARCH_FREE_ORDER` = `[duckduckgo, searxng]`; an explicit list must have one entry or more, real providers only, no
duplicates); `auto_cooldown_seconds: float = 120` (5 to 3600). Both reload live through the existing `maps` / `web_search`
groups (a reload builds a new chain: circuits reset; probes and their rate limit survive). The schema marks `provider` with
`x-provider-family` and `auto_order` with `x-ordered` + an items enum without `auto`. `config/config.yaml` documents both keys.

**Services**: every provider is built at start and on reload (`build_providers`, no network). Named mode: `self.provider` runs
every operation exactly as before (no chain, ids unprefixed, `providers_tried` never added). Auto mode: `MapsService._run` /
`WebSearchService.search` call `chain.run` with the operations the call needs (`geocode` only when a location is text; `route`
for trips; the search `kind`). Results carry `provider` (who answered) and, after a failover, `providers_tried`
(`[{provider, failure, message}]`). Maps place ids in auto are `<provider>:<id>`; `get_place_details` accepts the id with or
without the prefix (an unprefixed id goes to the first provider whose `owns_place_id` matches: OSM `node|way|relation/N`,
Google `[A-Za-z0-9_-]{10,}`), runs it with `run_on` and never fails over; in named mode a prefix naming the active provider is
stripped and another provider's prefix is refused (`bad_request`, "search again"). Directions, route options, ETA, distance
and map view geocode and route inside ONE provider attempt, so a failure anywhere restarts the whole operation on the next.

**Admin**: `GET /admin/providers` keeps `providers` (active provider per family, as before) and adds `families`: per family the
mode (`auto` with `order`, or `named` with `active`) and EVERY provider's readiness plus `in_use` and `last_probe`; never a key
(the `.env` variable name only). `POST /admin/providers/{family}/{provider}/probe` (admin router; families `web_search`,
`maps`; unknown = 404): maps geocodes `PROBE_PLACE` ("Eiffel Tower, Paris"), search sends `PROBE_QUERY` ("weather", limit 1);
429 with `Retry-After` within a minute; every attempt is audited (`provider_probe`, outcome ok / failure kind /
rate_limited); the result never changes readiness or a circuit. `PUT/GET /system/settings` return `warnings`
(`provider_settings_warnings`): `provider: auto` with no READY provider in the order is saved but warned. Admin panel:
Settings shows readiness chips under each family's `provider`, `auto_order` as a ranked list (Up / Down / Remove, add from the
rest, each with its readiness chip) and the warnings; Resources has a Providers card (mode, readiness, circuit, last failure,
last probe, a Probe button behind a confirmation). Pure helpers in `static/js/providers_model.js`.

**Tests**: `tests/common/test_provider_chain.py` (31), `tests/maps/test_maps_auto.py` (16), `tests/websearch/test_web_search_auto.py`
(9), `tests/config/test_provider_auto_settings.py` (12), `tests/server/test_provider_admin_api.py` (3),
`tests/admin/js/providers_model.test.mjs` (4) and one case in `tests/admin/js/settings_schema.test.mjs`. Every provider talks to
an `httpx.MockTransport`; no test reaches a real service.

**Not built / differences from the draft**: circuits are per process (8). Phase D unchanged. The trace Overview (PAI-OBS-009)
shows each `provider.chain` under its tool call since its version 1.2 (ISS-0357).

## 11. Phase E: allowances and weighted routing (as built 2026-12-16)

**Problem.** Free tiers are allowances, not rates: e.g. Tavily 1,000 credits a month, SerpApi 250 searches a month, Serper 2,500
one-time credits, Exa $10 a month, Firecrawl 1,000 credits a month (2 per search). With the phase B order the first ready provider
takes every request until it is used up, then fails with 429 every `auto_cooldown_seconds`, and the rest sit idle.

**Settings** (`config/models/provider_order.py`, `web_search.py`; reloadable in the `web_search` group):

```yaml
web_search:
  provider: auto
  auto_strategy: weighted          # ordered (default, phase B behaviour) | weighted
  auto_order: [duckduckgo, tavily, serper, serpapi]
  quotas:
    tavily:  {limit: 1000, period: month, reserve: 20}
    serpapi: {limit: 250,  period: month}
    serper:  {limit: 2500, period: once, expires: 2027-06-30}
    firecrawl: {limit: 1000, period: month, cost_per_call: 2}
```

`ProviderQuota`: `limit` (>= 1), `period` (`QuotaPeriod`: `day`, `month`, `once`; UTC), `cost_per_call` (>= 1), `reserve` (< limit,
never spent by auto), `expires` (`once` only; lapsed credits count as used up). Unknown keys and `auto` as a key are refused.

**Ledger** (`pai_providers/quota.py`, formerly `pai/common/provider_quota.py`, `QuotaLedger`): units spent per provider in its current period (`2026-12-16`,
`2026-12`, `once`); a new period starts at zero. Persisted as one JSON file per family
(`<storage.data_directory>/provider_usage/web_search.json`, written atomically off the event loop; an unreadable file is logged
and counting restarts at zero). The service owns ONE ledger for its life, so a settings reload (new chain) keeps the counts.
`status()` -> `QuotaStatus` (`limit`, `reserve`, `used`, `remaining` = limit - reserve - used, `period`, `resets_at`, `expires`).

**Chain** (`ProviderChain(strategy=, quotas=, ledger=, rng=)`): a provider with a quota is metered.
- Every attempt on a metered provider is counted BEFORE the call (`cost_per_call`), whatever the outcome: a failed or timed out
  call may still be billed, so counting it errs on the side of saving the allowance. `run_on` counts too.
  The check "does one more call fit" and the count are one step under the ledger's lock (`QuotaLedger.record` returns False
  when it does not fit), so concurrent requests cannot both take the last units; the loser skips the provider as used up.
- A metered provider whose remaining allowance is below one call is `ReadinessState.QUOTA_EXHAUSTED` (detail: "allowance used
  N of M; renews <date>") and skipped like any not-ready provider; every metered provider's readiness carries `quota`.
- `attempt_order()`: `ordered` = `auto_order`. `weighted` = the places the metered providers hold in `auto_order` are refilled by a
  weighted draw without replacement (Efraimidis-Spirakis in log form, `log(u) / w`, because `u ** (1/w)` underflows for pace
  weights of about 1e-4) with weight = CALLS left (remaining // cost_per_call) / seconds left in the period (`once` without `expires`: a 30-day horizon, so the
  weight is proportional to what is left). Unmetered providers keep their place, so `[duckduckgo, tavily, serper]` means "free
  first, paid by pace as the fallback and for kinds duckduckgo cannot do", and `[tavily, serper, duckduckgo]` means "paid by pace,
  free as the last resort". A provider spent faster than its pace gets a smaller weight, so the split corrects itself.
- The `provider.chain` span carries `strategy` and the drawn `order`.
- A named provider (not `auto`) ignores `quotas` and is not counted.

**Admin.** `GET /admin/providers` rows carry `quota` (and the family `strategy`); Resources shows "used 12 / 1000 this month,
renews 2027-01-01" under the readiness chip and an "allowance used up" chip; the mode reads "auto (weighted): ...". Settings
edits `quotas` as JSON and `auto_strategy` as a dropdown (generic schema rendering).

**New providers** (same phase): `exa` (web, news) and `firecrawl` (web, news, images), keys `WEB_SEARCH__EXA_API_KEY`,
`WEB_SEARCH__FIRECRAWL_API_KEY`; see [web_search](web_search.md).

**Tests**: `tests/common/test_provider_quota.py` (18: settings validation, periods roll over, status and renew dates, lapsed
one-time credits, cost per call, file survives a restart and leaves no temp file, unreadable file, pace weight, used-up
provider skipped and shown, failed call counted, `run_on`, ordered never moves, weighted keeps free places and splits 1000:250
as 80:20, steers away from an overspent provider, used-up last, unknown provider refused, five concurrent requests and one
unit left take it once, a call that does not fit is refused),
`tests/websearch/test_web_search_auto.py` (2 new), `tests/websearch/test_exa_firecrawl.py` (11),
`tests/admin/js/providers_model.test.mjs` (1 new). No real provider is called.

## 12. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-15 | Draft: auto mode, readiness, failover rules, circuit breaker, provider-specific ids |
| 1.0 | 2026-12-15 | Phases A to C built with the section 9 defaults; "As built" section 10 |
| 1.1 | 2026-12-16 | Phase E: provider allowances, persistent usage counts, `auto_strategy: weighted`; `exa` and `firecrawl` web search providers (section 11) |
| 1.2 | 2026-12-16 | Fix (ISS-0359): the pace weight counted units, not calls, so a provider whose call costs 2 units (Firecrawl) got the share of twice its searches and ran out early; it now uses calls left. Test `test_the_weight_counts_calls_so_a_two_credit_search_gets_half_the_share` |
| 1.3 | 2026-12-22 | Chain, readiness, failure kinds, ledger and the `AutoStrategy` / `QuotaPeriod` / `ProviderQuota` models moved to the standalone `pai-providers` package (PAI-BIP-011); `provider_order.py` re-exports the models |

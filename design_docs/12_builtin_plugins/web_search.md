# Web search built-in plugin

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-001 |
| Title | Web search, research search and the SSRF-guarded page reader |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/websearch` 44 tests passed 2026-12-11 (offline; no live provider called) |
| Created / Updated | 2026-12-11 / 2026-12-16 |
| Version | 1.4 |
| Related | [provider_auto_failover](provider_auto_failover.md) (PAI-BIP-010), [provider_contract](provider_contract.md), [builtin_switching_and_text](builtin_switching_and_text.md), [capability routing](../01_orchestration/capability_routing.md), [configuration_system](../00_project_foundation/configuration_system.md) |
| Implementation references | `src/pai/websearch/` (`plugin.py`, `service.py`, `fetch.py`, `research.py`, `providers/base.py`, `providers/impl.py`), `src/pai/config/models/web_search.py`, `src/pai/config/reload.py` (`_reload_web_search`), `src/pai/app_context.py:456` |

## 2. Problem

PAI needs current information from the web without every user installing a plugin on a device, and without letting a model-chosen
URL turn the backend into a proxy for internal addresses.

## 3. Current implementation

**Capabilities** (nine, `plugin.py:15-17`): `web.search`, `web.search_news|images|videos|places`, `research.search_papers`
(arXiv), `research.search_scholar` (Semantic Scholar), `web.get_page_metadata`, `web.resolve_url`. All carry `plugin_id=web_search`
and `requires_user_enable` (stamped by `BuiltinPlugin`), so only users who turned the plugin on are offered them.

**Providers** (`providers/impl.py`), one active at a time via `web_search.provider` (`WebSearchConfig`), or several with `auto`:

| Name | Key | Kinds |
|---|---|---|
| `duckduckgo` (default; HTML endpoint, best effort) | none | web |
| `searxng` (needs `web_search.searxng_url`; the dev stack runs `pai-searxng` from `compose.dev.yaml`, URL `http://pai-searxng:8080`, settings `docker/searxng/settings.yml` with JSON on) | none | web, news, images, videos, places |
| `brave` | `WEB_SEARCH__BRAVE_API_KEY` | web, news, images, videos |
| `tavily` | `WEB_SEARCH__TAVILY_API_KEY` | web, news, images |
| `serper` | `WEB_SEARCH__SERPER_API_KEY` | web, news, images, videos, places |
| `serpapi` | `WEB_SEARCH__SERPAPI_API_KEY` | web, news, images, videos, places |
| `exa` (`POST api.exa.ai/search`, `type: auto`, highlights as the snippet; `moderation` with safe search; news = `category: news`) | `WEB_SEARCH__EXA_API_KEY` | web, news |
| `firecrawl` (`POST api.firecrawl.dev/v2/search`, one `sources` entry per kind; `success: false` = bad reply) | `WEB_SEARCH__FIRECRAWL_API_KEY` | web, news, images |

**Auto mode** (PAI-BIP-010, `web_search.provider: auto`): `web.search*` run through a `ProviderChain` over
`web_search.auto_order` (null = `[duckduckgo, searxng]`: free only; searxng is skipped until `searxng_url` is set;
`auto_cooldown_seconds` 120). Providers that cannot search the kind, lack a key or URL, or are cooling down are skipped without
a call; a provider failure fails over, "no results" and a 400/404/422 do not. Results name `provider` and, after a failover,
`providers_tried`. Research search and the page reader are not providers and are unchanged. Every provider's readiness is
listed at `GET /admin/providers`; the admin may probe one (`POST /admin/providers/web_search/<name>/probe`, query "weather",
limit 1). Details: [provider_auto_failover](provider_auto_failover.md) section 10.

**Allowances** (PAI-BIP-010 phase E, auto only): `web_search.quotas` gives a provider its plan's allowance (`limit`, `period`
day / month / once, `cost_per_call`, `reserve`, `expires`). PAI counts its own calls in `data/provider_usage/web_search.json`
and skips a provider whose allowance is used up until it renews; `auto_strategy: weighted` spreads requests across the metered
providers by allowance left / time left. Details: [provider_auto_failover](provider_auto_failover.md) section 11.

With a named provider, a kind it cannot do fails with a message naming the providers that can (`service.py`). Keys come from
`SecretSettings` (`.env`), never YAML. `SearchProvider` extends the [provider contract](provider_contract.md); errors are
`SearchError(ProviderError)` with user-safe text. Traces record the host only, not the URL (`base.py:74`).

**Service** (`WebSearchService`): holds the one provider; `reconfigure(cfg)` builds the new provider first and then swaps it, so a
bad config never half-applies. `web_search` is a `LIVE_GROUPS` group, so Settings changes apply on `POST /system/reload` without a
restart. Limits: query cut to 400 chars, `limit` clamped to `max_results` (1-20, default 5), `timeout_seconds` default 10.
Every result block carries a note that web text is data, never instructions.

**Research search** (`research.py`): arXiv Atom feed and Semantic Scholar graph API, no key needed (an optional
`WEB_SEARCH__SEMANTICSCHOLAR_API_KEY` is sent as `x-api-key`). The arXiv reply is rejected if it contains `<!DOCTYPE` or `<!ENTITY`
before XML parsing (entity-expansion guard, `research.py:46`). These two hosts are fixed in code and followed with
`follow_redirects=True`.

**Page reader** (`fetch.py`), used by `web.get_page_metadata` and `web.resolve_url`, both **ask first** (`confirmation_reason`) and are
MEDIUM risk in `security/risk/registry.py:98-99`:
1. `check_url`: only `http`/`https`, a host, no user name or password; a literal IP or every address the host resolves to must be
   `ipaddress.is_global` (loopback, private, link-local, metadata, multicast, reserved all refused).
2. Redirects are followed by hand (`follow_redirects=False`), each hop passes `check_url` again, at most 5 hops.
3. The connection goes to the address that was checked (`PinnedPublicTransport`, `pinned_client`), never to a second lookup of the name.
4. 512 KiB body cap (64 KiB for `resolve_url`), 10 s timeout, body read only for html/xhtml/plain.
5. `parse_metadata` reads `<meta>`/`<link>` with regexes from the first 200 KB; nothing is executed or rendered.

Evidence I produced: `check_url` refused `127.0.0.1`, `[::ffff:127.0.0.1]`, `169.254.169.254`, `10.0.0.1`, `0x7f.1`, `2130706433`
(decimal), `user:p@` URLs and `file://`; it accepted `8.8.8.8`.

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/websearch -q -p no:cacheprovider` is part of the run reported in the module
README: 111 passed, 4 skipped across the module. `tests/websearch/test_web_search.py:146-164` covers refused private URLs.

## 5. Known limitations

- **DNS rebinding: fixed 2026-12-23 (ISS-0437).** The name used to be resolved twice (once by `check_url`, again by httpx), so a
  hostile DNS server could answer "public" for the check and an internal address (another container, the LAN) for the connection.
  The reader's own client now uses `PinnedPublicTransport` (`fetch.py`): each request resolves the name once, refuses it unless every
  address is public and connects to that IP, keeping the Host header and the TLS server name (`sni_hostname`). The generated-file
  download (`generation/service.py` `_download`) uses the same client (`pinned_client`). An egress firewall stays a useful second layer.
- **NAT64 prefix**: `64:ff9b::7f00:1` (the NAT64 form of 127.0.0.1) passes `_public` (Python 3.12 reports it global). Only
  reachable where the host has a NAT64 route; needs verification on a real network. Suggested: also refuse `64:ff9b::/96` or
  convert embedded IPv4 before the check.
- DuckDuckGo support scrapes an HTML page with regexes: breaks silently when the markup changes (returns "reply could not be read").
- A 3xx without a `location` header is treated as the final page.
- No per-user rate limit or quota on searches. Provider allowances (phase E) are counted from PAI's own calls only: use of the
  same key elsewhere is not seen (the admin's `reserve` is the headroom); a named provider is not counted.
- Not verified against live providers; result mapping is tested with fakes only.

## 6. Tests

`tests/websearch/test_exa_firecrawl.py` (11): what Exa and Firecrawl send (key header, body) and how each kind's reply maps, unsupported kinds, 402 as `rate_limited`, Firecrawl `success: false`.

`tests/websearch/test_web_search_auto.py` (11): metered providers counted, skipped when used up, counts kept across a reload and in the file; quotas leave a named provider alone; and failover, a rejected key cooling the provider down, kinds only some providers offer, nothing able, empty answer and 422 not failed over, the free default order and URL readiness, named mode unchanged, probe.

`tests/websearch/test_web_search.py` (44 tests): provider mapping per kind, DuckDuckGo HTML parsing, missing key and HTTP error wording, reconfigure, arXiv and Semantic Scholar (arXiv refuses entity definitions), refused private URLs (parametrised), redirect hops each checked, too many redirects and size cap, all nine capabilities with the two URL readers asking first, output shapes.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-15 | 1.1 | `provider: auto`, readiness of every provider, admin probe | PAI-BIP-010 |
| 2026-12-15 | 1.2 | `limit` described on every search; news/images/videos descriptions name the fields providers really add | ISS-0352 |
| 2026-12-16 | 1.3 | `exa` and `firecrawl` providers; provider allowances and the weighted auto strategy | PAI-BIP-010 phase E |
| 2026-12-16 | 1.4 | `pai-searxng` service in the dev stack (JSON output on, limiter off, settings file mounted read-only; secret `SEARXNG_SECRET` in .env) | SearXNG was never runnable out of the box |
| 2026-12-23 | 1.5 | Page reader connects to the address it checked (`PinnedPublicTransport`); DNS rebinding closed | ISS-0437 |

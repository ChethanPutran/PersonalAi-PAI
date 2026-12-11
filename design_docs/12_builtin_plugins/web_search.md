# Web search built-in plugin

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-001 |
| Title | Web search, research search and the SSRF-guarded page reader |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/websearch` 44 tests passed 2026-12-11 (offline; no live provider called) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [provider_contract](provider_contract.md), [builtin_switching_and_text](builtin_switching_and_text.md), [capability routing](../01_orchestration/capability_routing.md), [configuration_system](../00_project_foundation/configuration_system.md) |
| Implementation references | `src/pai/websearch/` (`plugin.py`, `service.py`, `fetch.py`, `research.py`, `providers/base.py`, `providers/impl.py`), `src/pai/config/models/web_search.py`, `src/pai/config/reload.py` (`_reload_web_search`), `src/pai/app_context.py:456` |

## 2. Problem

PAI needs current information from the web without every user installing a plugin on a device, and without letting a model-chosen
URL turn the backend into a proxy for internal addresses.

## 3. Current implementation

**Capabilities** (nine, `plugin.py:15-17`): `web.search`, `web.search_news|images|videos|places`, `research.search_papers`
(arXiv), `research.search_scholar` (Semantic Scholar), `web.get_page_metadata`, `web.resolve_url`. All carry `plugin_id=web_search`
and `requires_user_enable` (stamped by `BuiltinPlugin`), so only users who turned the plugin on are offered them.

**Providers** (`providers/impl.py`), one active at a time via `web_search.provider` (`WebSearchConfig`):

| Name | Key | Kinds |
|---|---|---|
| `duckduckgo` (default; HTML endpoint, best effort) | none | web |
| `searxng` (needs `web_search.searxng_url`) | none | web, news, images, videos, places |
| `brave` | `WEB_SEARCH__BRAVE_API_KEY` | web, news, images, videos |
| `tavily` | `WEB_SEARCH__TAVILY_API_KEY` | web, news, images |
| `serper` | `WEB_SEARCH__SERPER_API_KEY` | web, news, images, videos, places |
| `serpapi` | `WEB_SEARCH__SERPAPI_API_KEY` | web, news, images, videos, places |

A kind a provider cannot do fails with a message naming the providers that can (`service.py:35-38`). Keys come from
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
3. 512 KiB body cap (64 KiB for `resolve_url`), 10 s timeout, body read only for html/xhtml/plain.
4. `parse_metadata` reads `<meta>`/`<link>` with regexes from the first 200 KB; nothing is executed or rendered.

Evidence I produced: `check_url` refused `127.0.0.1`, `[::ffff:127.0.0.1]`, `169.254.169.254`, `10.0.0.1`, `0x7f.1`, `2130706433`
(decimal), `user:p@` URLs and `file://`; it accepted `8.8.8.8`.

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/websearch -q -p no:cacheprovider` is part of the run reported in the module
README: 111 passed, 4 skipped across the module. `tests/websearch/test_web_search.py:146-164` covers refused private URLs.

## 5. Known limitations

- **DNS is resolved twice** (once by `check_url`, again by httpx), so a hostile DNS server can answer differently the second time
  (documented in `fetch.py:1-11`; the stated second layer is an egress firewall). Not mitigated in code.
- **NAT64 prefix**: `64:ff9b::7f00:1` (the NAT64 form of 127.0.0.1) passes `_public` (Python 3.12 reports it global). Only
  reachable where the host has a NAT64 route; needs verification on a real network. Suggested: also refuse `64:ff9b::/96` or
  convert embedded IPv4 before the check.
- DuckDuckGo support scrapes an HTML page with regexes: breaks silently when the markup changes (returns "reply could not be read").
- A 3xx without a `location` header is treated as the final page.
- No per-user rate limit or quota on searches (provider quotas are the only brake).
- Not verified against live providers; result mapping is tested with fakes only.

## 6. Tests

`tests/websearch/test_web_search.py` (44 tests): provider mapping per kind, DuckDuckGo HTML parsing, missing key and HTTP error wording, reconfigure, arXiv and Semantic Scholar (arXiv refuses entity definitions), refused private URLs (parametrised), redirect hops each checked, too many redirects and size cap, all nine capabilities with the two URL readers asking first, output shapes.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

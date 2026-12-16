# Web search: the built-in `web_search` plugin

A service family (PAI-BIP-009) behind a user switch. Design: [PAI-BIP-001](../../../design_docs/12_builtin_plugins/web_search.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`web_search_plugin_info`, the switch) and the family declaration (`PLUGIN`, prefixes `web.`, `research.`) |
| `handlers.py` | the `web.search*`, `research.search_papers|scholar`, `web.get_page_metadata|resolve_url` capabilities and schemas |
| `service.py` | builds every provider (readiness for the admin) and runs operations on the ONE named in `web_search.provider`, or through a `ProviderChain` over `auto_order` with `provider: auto` (PAI-BIP-010); reloadable from Settings |
| `providers/` | the search providers; keys in `.env` (`WEB_SEARCH__<NAME>_API_KEY`) |
| `research.py` | academic search without a key (arXiv, Semantic Scholar) |
| `fetch.py` | server-side page fetch for the URL readers |

- **Safety.** The URL readers fetch from the server, so `fetch.py` is an SSRF guard: http(s) only, public addresses only,
  every redirect hop checked, byte cap and timeout; they are MEDIUM risk and ask first. Results are untrusted web text.
- **Auto mode.** `web.search*` go through a `ProviderChain` with `provider: auto` (the search kind decides which providers
  can be tried); research search and the URL readers are not providers and never fail over.
- **Allowances** (PAI-BIP-010 phase E). `web_search.quotas` meters a provider (counted per period in one `QuotaLedger`
  the service keeps across reloads); `auto_strategy: weighted` spreads requests by allowance left. Auto mode only.

Tests: `.venv/bin/python -m pytest tests/websearch -q`.

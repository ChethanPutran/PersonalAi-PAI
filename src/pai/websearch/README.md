# Web search: the built-in `web_search` plugin

A service family (PAI-BIP-009) behind a user switch. Design: [PAI-BIP-001](../../../design_docs/12_builtin_plugins/web_search.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`web_search_plugin_info`, the switch) and the family declaration (`PLUGIN`, prefixes `web.`, `research.`) |
| `handlers.py` | the `web.search*`, `research.search_papers|scholar`, `web.get_page_metadata|resolve_url` capabilities and schemas |
| `service.py` | holds the ONE active provider; `web_search.provider` is reloadable from Settings |
| `providers/` | the search providers; keys in `.env` (`WEB_SEARCH__<NAME>_API_KEY`) |
| `research.py` | academic search without a key (arXiv, Semantic Scholar) |
| `fetch.py` | server-side page fetch for the URL readers |

- **Safety.** The URL readers fetch from the server, so `fetch.py` is an SSRF guard: http(s) only, public addresses only,
  every redirect hop checked, byte cap and timeout; they are MEDIUM risk and ask first. Results are untrusted web text.

Tests: `.venv/bin/python -m pytest tests/websearch -q`.

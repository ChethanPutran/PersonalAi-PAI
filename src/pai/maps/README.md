# Maps: the built-in `maps` plugin

A service family (PAI-BIP-009) behind a user switch (off until the user enables it in Settings > Plugins). Design:
[PAI-BIP-002](../../../design_docs/12_builtin_plugins/maps.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`maps_plugin_info`, the switch) and the family declaration (`PLUGIN`, retrieval keywords) |
| `handlers.py` | the `maps.*` capabilities with their parameter and result schemas |
| `service.py` | builds every provider (readiness for the admin) and runs operations on the ONE named in `maps.provider`, or through a `ProviderChain` over `auto_order` with `provider: auto` (PAI-BIP-010); reloadable from Settings |
| `providers/` | `osm` (no key: Nominatim, Overpass, OSRM; public servers are rate limited) and `google` (`MAPS__GOOGLE_API_KEY`; Geocoding API, Places API (New), Routes API) |
| `geo.py` | distances and bearings, computed in code |

- **Safety.** Maps never reads a device's GPS: every position is `{lat, lng}` or an address the caller gives (geocoded,
  first match reported back). Place and step text is untrusted map data. Travel times are typical, no live traffic.
- **Auto mode.** An operation is one closure over ONE provider (`_run`), so a trip's geocode and route never mix providers;
  place ids are `<provider>:<id>` in auto and details always go to the issuer. Raise `MapsError(..., failure=...)` with a
  `ProviderFailure` for provider problems; leave the kind out for "not found" / bad input (never failed over).

Tests: `.venv/bin/python -m pytest tests/maps -q`.

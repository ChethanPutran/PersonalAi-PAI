# Maps: the built-in `maps` plugin

A service family (PAI-BIP-009) behind a user switch (off until the user enables it in Settings > Plugins). Design:
[PAI-BIP-002](../../../design_docs/12_builtin_plugins/maps.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`maps_plugin_info`, the switch) and the family declaration (`PLUGIN`, retrieval keywords) |
| `handlers.py` | the `maps.*` capabilities with their parameter and result schemas |
| `service.py` | holds the ONE active provider; `maps.provider` is reloadable from Settings |
| `providers/` | `osm` (no key: Nominatim, Overpass, OSRM; public servers are rate limited) and `google` (`MAPS__GOOGLE_API_KEY`) |
| `geo.py` | distances and bearings, computed in code |

- **Safety.** Maps never reads a device's GPS: every position is `{lat, lng}` or an address the caller gives (geocoded,
  first match reported back). Place and step text is untrusted map data. Travel times are typical, no live traffic.

Tests: `.venv/bin/python -m pytest tests/maps -q`.

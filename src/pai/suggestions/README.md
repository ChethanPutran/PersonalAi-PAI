# suggestions

PAI brings something up by itself and may offer to do one thing about it (PAI-AGT-008). Off by default
(`suggestions.enabled`).

| File | What |
|---|---|
| `models.py` | Kinds, levels, states, records |
| `rules.py` | Pure code: the fixed words, name cleaning, quiet hours |
| `store.py` | Offers and each user's levels |
| `service.py` | Sources (device reports, watch pushes), limits, the user's answers |

Rules that keep it safe:

- The words come from a fixed list. A name is cleaned and cut; no log, error or result text is used.
- An offer is a suggestion of a chat message. Taking it runs the stored text once, and every acting step asks.
- Only the signed-in user raises a level. Nothing here is a capability.

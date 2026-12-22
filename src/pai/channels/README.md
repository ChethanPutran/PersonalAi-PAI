# channels

Live, device-originated streams (first kind: `log.tail`) relayed through the backend to the owner's viewers.

- `models.py`, `descriptor.py`, `kinds/`, `schema/`: what a channel is and which kinds exist.
- `service.py`, `state.py`, `ring.py`, `tickets.py`, `transport.py`: opening, buffering (bounded ring), single-use viewer tickets and the WebSocket relay.
- Routes: `pai.api.routes.channels`. Nothing here is reachable from chat, a schedule or an agent (no capability; `channel.` is denied to agents).
- Design: `design_docs/04_communication/channels_design.md` and `channels_log_tail.md`. Tests: `tests/channels`.

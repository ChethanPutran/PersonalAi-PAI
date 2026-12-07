# Live terminal

A shell on one of the owner's devices, opened from the app or the admin panel (Devices -> Open terminal).

Gates (all must hold, the device re-checks the first one on every open and every keystroke batch):
1. The owner's per-device switch `allow_terminal` is on (off by default; `PUT /devices/{id}/terminal-access`; audited).
2. The caller owns the device ("not found" otherwise, admins included).
3. The caller re-enters their account password for every session (5 wrong tries per 5 minutes locks it).
4. The device is connected.

Flow: `POST /terminal/sessions {device_id, password}` -> `{session_id, ticket}` -> `WS /terminal/{id}/stream?ticket=&cols=&rows=`
(ticket is single use, 60 s; the login token never goes in a URL). Not a capability: chat, schedules and agents cannot reach it.

Nothing typed or printed is stored or logged; only who opened which device, when, and for how long. Sessions end when the
viewer leaves, the device disconnects, the switch goes off, 15 minutes pass without input, or after 8 hours.

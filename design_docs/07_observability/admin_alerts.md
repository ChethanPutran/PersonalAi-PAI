# Admin Alerts (fixed rules over what PAI already measures)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-010 |
| Title | Admin Alerts: eight fixed rules checked every minute, alert history in the database, entries in the admins' notification feed |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/alerts`, `tests/admin/test_admin_alerts.py`, `tests/admin/js/alerts_model.test.mjs`, headless Chromium screenshots) |
| Created / Updated | 2026-12-17 / 2026-12-17 |
| Version | 1.1 |
| Related | [notification_feed.md](../04_communication/notification_feed.md) (PAI-COM-011), [logging_and_health.md](logging_and_health.md), [ui_redesign.md](../13_frontend/ui_redesign.md) (board AdminAlerts), [admin_panel.md](../09_api_and_server/admin_panel.md) |
| Implementation references | `src/pai/alerts/` (`models.py`, `rules.py`, `signals.py`, `service.py`), `src/pai/config/models/alerts.py`, `src/pai/api/routes/alerts.py`, `AlertModel` in `src/pai/storage/models.py`, `src/pai/api/admin/static/js/views/alerts.js`, `js/alerts_model.js`, `css/quiet_alerts.css` |

## 2. Problem Statement

PAI already measures most things an operator wants to hear about (devices' last contact, provider circuit breakers, request
outcomes on the event bus, per-user LLM usage against limits, database round trip, device disk/memory reports, cloud server
hours), but nothing watched them: an admin found out a device had dropped or a provider stopped answering only by opening the
right page. The quiet admin boards include an Alerts page (ISS-0369) that had no backend.

## 3. Goals and Non-Goals

### Goals
- A fixed set of rules, each with an on/off switch, a threshold, a severity and whether admins get a bell entry.
- Alerts with states firing -> acknowledged -> resolved, one open alert per rule + subject (deduplicated), resolved by itself
  when the cause goes away, kept in the database with retention.
- Delivery to the admin panel (live, through the admin event stream) and to every admin's notification feed (PAI-COM-011).
- No model call: every rule is plain code over signals PAI already has.

### Non-Goals
- User-defined rules or expressions, e-mail/SMS/webhook delivery (PAI sends no e-mail), paging/escalation.
- Watching the PAI server from outside (a server that is down cannot raise its own alert).
- Alerting on one failed task: that is the user's notification; the admin rule looks at the failure RATE.

## 4. Current Implementation

### 4.1 Rules (`pai/alerts/rules.py`, pure)

Each rule is a function `(Signals, AlertRuleConfig, AlertsConfig, now) -> list[Finding] | None`; `None` means its signal
could not be read, and then the rule changes nothing (no fire, no resolve) and the view marks it "could not be checked".

| Rule (`AlertRuleName`) | Subject | Fires when | Default |
|---|---|---|---|
| `device_offline` | device | a device is not online and its last contact is older than the threshold (minutes); a device silent for longer than `device_offline_lookback_hours` (168) does not OPEN a new alert (an old, forgotten device is not news) but keeps an open one open | 10 min, warning |
| `provider_failing` | provider (`family:name`) | a web search or maps provider that is in use (named, or in the auto order) has its circuit open | warning (no threshold) |
| `request_failures` | server | in the last `request_failures_window_minutes` (15) at least `request_failures_min_count` (5) requests finished and the failed share is >= threshold; counted from `dag.completed` / `dag.failed` on the bus (a completed request with failed steps counts as failed) | 50 %, critical |
| `usage_near_limit` | user | a user with a monthly limit has used >= threshold % of it (`UsageGuard.status`) | 80 %, info |
| `database_unhealthy` | database | `Database.health()` is unreachable, or its round trip is >= threshold ms | 500 ms, critical |
| `device_resources_high` | device | an online device's latest, non-stale resource report has disk or memory >= threshold % | 90 %, warning |
| `server_quota` | cloud server | a managed server with an hours limit has used >= threshold % of it this month | 100 %, warning |

### 4.2 Signals (`pai/alerts/signals.py`)
`ContextSignals(context).read()` gathers one `Signals` snapshot; each source is read through `_guard`, so one failing source
(e.g. no managed servers configured) only skips its rule.

### 4.3 Service (`pai/alerts/service.py`)
`AlertService` (started in the lifespan after the admin history, stopped before watches) runs `check()` + `prune()` every
`check_interval_seconds` (60). `check()` holds a lock, reconciles each rule's findings with its open alerts (open new, refresh
`last_seen_at`/detail of existing, auto-resolve the rest with `resolved_by="auto"`); a switched-off rule resolves its open
alerts with `resolved_by="rule_off"`. Every change is published as `alert.changed` `{change, alert}` (admin SSE pattern
`alert.*`), and, when the rule's `notify` is on, written to every admin's notification feed (`kind=alert`,
`subject_type=alert`; info -> INFO, warning -> ATTENTION, critical -> ERROR; an auto-resolve adds an INFO "came back" entry).
`prune()` deletes resolved alerts older than `retention_days` (90), then the oldest resolved beyond `max_alerts` (5000).
Open alerts are never pruned.

### 4.4 Config (`alerts`, reloadable)
`AlertsConfig`: `enabled`, `check_interval_seconds`, `retention_days`, `max_alerts`, `device_offline_lookback_hours`,
`request_failures_window_minutes`, `request_failures_min_count`, `rules.<name>.{enabled, threshold, severity, notify}`.
In `LIVE_GROUPS` (`pai/config/reload.py`): Reload system applies it to the running service.

### 4.5 Routes (`pai/api/routes/alerts.py`, admin only; 404 "alerts are off on this server" when disabled)
- `GET /admin/alerts?open=&state=&rule=&severity=&limit=&before=` -> `AlertPage` (newest first, `next_before`).
- `POST /admin/alerts/{id}/acknowledge`, `POST /admin/alerts/{id}/resolve` (audited `alert_acknowledge` / `alert_resolve`).
- `GET /admin/alerts/rules` -> `RulesOut`; `PUT /admin/alerts/rules/{rule}` (`RuleUpdate`): saved like Settings
  (`save_settings_changes` -> `config/overrides.yaml`), applied at once, audited `alert_rule_update`.
- `POST /admin/alerts/check` -> `CheckReport` (the "Check now" button).

### 4.6 View (`js/views/alerts.js`, both looks)
Manage -> Alerts (after Audit log). Rules card: name, description, where it goes ("In panel" / "In panel + bell"), switch;
clicking a rule edits threshold (hidden when the rule has none), severity and the bell. Recent card: All | Open, a dot by
severity (green once resolved), title, state and detail, Acknowledge / Resolve on open alerts, "Today 11:02" times. Reloads on
`alert.*` events.

### 4.7 Deliberate differences from the board (AdminAlerts)
- "New rule" is "Check now": the rules are a fixed set.
- No "Email" delivery: PAI sends no e-mail; delivery is "In panel" or "In panel + bell".
- "Server unreachable" is the Database rule (a server cannot report itself down); "Task failed" is the request failure-rate rule.
- Each alert row shows its state and detail under the title, and the action buttons, so the list is usable without colour.
- No count badge on the nav item or Overview (the board shows none).

## 8. Implementation Status

Implemented (this change). Checked in headless Chromium against an isolated server (quiet light/dark and HUD at 1440x900).

## 9. Testing and Validation

- `.venv/bin/python -m pytest tests/alerts tests/admin/test_admin_alerts.py -q`: each rule (fires, stays quiet, missing
  signal = skipped), fire/refresh/auto-resolve, lookback, acknowledge/resolve, rule off, notify off, severity -> feed level,
  bus request counting, page filters, prune, rules view, rule update validation; routes admin only, audited, 422s, off = 404.
- `node --test tests/admin/js/alerts_model.test.mjs`: tone, state words, how it closed, delivery, threshold text/parsing, recent order.
- `tests/admin/test_admin_event_sources.py`: `alert.*` is streamed to the admin panel.

## 10. Known Limitations and Future Work

- The request window is in memory: a restart starts it empty (no false alert, just a later one).
- Rules are fixed; a new rule is code (a function in `RULES`, a `RuleName`, a config field).
- `usage_near_limit` reads each user's status in turn; with thousands of users the check gets slower.
- Feed entries go to admins only; a user is not told that their own device is offline by this feature.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-17 | 1.0 | Initial document | Alerts board (ISS-0369) needed a backend |
| 2026-12-23 | 1.1 | Eighth rule `llm_route_failing` (threshold = calls in a row, default 3, critical; unit `calls`): `LLMRouter` records each call's outcome per route in `pai.llm.route_health.RouteHealth` (provider failures only: `PromptTooLarge`, a usage limit or a cancelled call do not count; streams too), `ContextSignals._llm_routes` reads it filtered to the routes' CURRENT provider + model, and the rule fires for a route whose last N calls all failed (title "Model route chat is failing", detail = model, provider and the last error). A success or a route moved to another model resolves it. In memory: a restart starts clean | ISS-0422: AIRouter retired `inclusionai/ling-3.0-flash` (HTTP 404) and five routes failed on every call for hours; replies fell back quietly and nothing told the admin. Tests: `tests/llm/test_route_health.py`, `tests/alerts/test_alert_rules.py` |

## 12. References

[notification_feed.md](../04_communication/notification_feed.md), [logging_and_health.md](logging_and_health.md),
`src/pai/common/provider.py` (circuit states), `src/pai/llm/limits.py` (`UsageGuard`), `src/pai/managed_servers/`.

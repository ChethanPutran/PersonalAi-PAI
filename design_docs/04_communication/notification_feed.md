# Notification Feed (server-side notification history)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-011 |
| Title | Per-user notification feed recorded from the event bus, read state, live `notification` frames |
| Module | [04 Communication](README.md) |
| Status | Approved |
| Implementation status | Implemented (backend and app tested with fakes; not run against a live stack) |
| Owner | Communication |
| Created / Updated | 2026-12-16 / 2026-12-16 |
| Version | 1.1 |
| Related Documents | [notifications.md](notifications.md) (FCM push), [sse_streaming.md](sse_streaming.md), [message_protocol.md](message_protocol.md), [ui_redesign.md](../13_frontend/ui_redesign.md) |
| Related ADRs | none |
| Implementation References | `src/pai/notifications/{feed,recorder}.py`, `src/pai/api/routes/notifications.py`, `src/pai/config/models/notification_feed.py`, `src/pai/storage/models.py` (`NotificationModel`), `src/pai/app_context.py` (`RecordingNotifier`), `src/pai/server/lifespan.py`, `frontend/lib/notifications/notification_feed_api.dart`, `frontend/lib/ui/notifications/pai_notifications.dart`, `frontend/lib/core/pai_links.dart` |

## 2. Problem Statement

The app's bell (quiet look, phase 7a) built its list on the device from what Home already loads: waiting approvals, tasks
finished in the last 24 hours and offline devices. Nothing was kept: a notification seen on the phone was still new on the
desktop, a watch that failed while the app was closed left no entry, and a request with ten steps showed ten rows.

## 3. Goals and Non-Goals

### Goals
- One per-user history the backend records from events it already publishes; nothing new is published for it.
- Read state on the server, so every device of the user agrees.
- Retention by age and a per-user cap; a fixed set of kinds (`StrEnum`), no model text in a row.
- Live: a new row reaches the user's connected devices at once, as the `plugin.operation` frames do.
- An older server without the feed keeps working: the app falls back to its own building.

### Non-Goals
- Preferences, quiet hours, per-kind switches (none yet).
- Replacing FCM push ([notifications.md](notifications.md)): a push still goes out where it did; the feed records it as well.

## 4. Design

**What is recorded** (`NotificationRecorder`, subscribed in the lifespan after the task publisher):

| Event | Kind | Notes |
|---|---|---|
| `task.confirmation_requested` | `approval_needed` (attention) | Title "<task name> needs your approval" (the event now carries `title`). Marked read when `task.confirmation_resolved` arrives. |
| `dag.started` / `dag.task_*` / `dag.completed` / `dag.failed` | `request_finished` / `request_failed` | Only requests with an acting step (a capability not starting with `chat.`); one row per request (`replace_request`: later stages update it); body "N of M steps did not finish" or "Finished. The result is ready in Activity"; `task_id` = the first acting step. |
| `device.disconnected` then no reconnect for `device_offline_grace_seconds` (120) | `device_offline` | A blip says nothing (the timer is cancelled on reconnect). |
| `device.connected` after an offline row | `device_online` | |
| `plugin.operation` with status failed | `plugin_failed` (error) | Body is the operation's stable plain message, never raw device text. |
| A connected service refused the user (written by `integrations/wiring.py`, not from an event) | `integration` (attention) | "Connect <service> again"; once per ended sign-in or token (PAI-PLG-019). Opens Capabilities. |
| `PushNotifier.notify` from the scheduler when a scheduled skill ended (PAI-ORCH-023) | `schedule` (info / error) | Title is the schedule's; the text is fixed, a step's own error stays in the history. Not repeated when it ends the same way within 30 minutes. Opens Automations. |
| `PushNotifier.notify` from watches, agents, transfers | `watch`, `agent`, `transfer` | `RecordingNotifier` wraps the notifier: it records, then forwards to FCM. An agent's body is replaced by "Open the agent to see it" (its text is model output). |

**Storage**: table `notifications` (`NotificationModel`): id, user_id, kind, level, title (<= 200), body (<= 400), subject
type/id, request_id, task_id, device_id, created_at, read_at. Each record prunes the user's rows older than
`retention_days` (30) and the oldest beyond `max_per_user` (500).

**API** (owner only, both 404 "notification feed is off on this server" when the feed is disabled):
- `GET /api/v1/notifications?limit=&before=` -> `NotificationPage{items, unread, next_before}` (newest first, limit <= 100).
- `POST /api/v1/notifications/read {ids: [...] | all: true}` -> `MarkReadOut{updated, unread}`; ids of other users are ignored.

**Live frame**: `{"type": "notification", "notification": <NotificationView>}` sent to each of the user's connected devices.

**Config** (`notification_feed`): `enabled` (true), `retention_days` (30), `max_per_user` (500),
`device_offline_grace_seconds` (120). Not reloadable (restart).

**App**: `PaiNotifications(server: HttpNotificationFeedApi)` lists the server's rows, refreshes when Home's data settles
(2 s debounce) and on opening the page, adds pushed frames at once, and posts read state (one row when opened, all on
"Mark all read"). A 404 switches it to the on-device building for good. Opening a row opens the exact item through
`PaiLinks` (task page, approval dialog, device selected; watch/agent/transfer/plugin open their tab).

## 5. Status with evidence

`tests/server/test_notification_feed.py` (7): an acting request recorded once across stages, a chat-only one not; approval
recorded and read once answered; a device blip says nothing, an outage and the reconnect are recorded; plugin failure and
service pushes land in the feed; retention, cap, paging and read; a disabled feed records nothing; owner-only routes on the
real app. App: `flutter test test/ui/quiet_notifications_test.dart test/ui/quiet_links_test.dart` (server list, unread,
frames, read posts, 404 fallback, goldens `quiet_notifications_feed_*`, deep links).

## 6. Known Limitations

1. Not run against a live stack or a real phone.
2. Requests whose DAG events are not published (a path that bypasses the DAG scheduler) are not recorded.
3. The device-offline timer is in memory: a backend restart during the grace period forgets it.
4. Paging (`before`) is in the API; the app reads the newest 50 only.

## 7. Tests

`.venv/bin/python -m pytest tests/server/test_notification_feed.py -q`; `flutter test test/ui/quiet_notifications_test.dart test/ui/quiet_links_test.dart`.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-16 | 1.0 | Feed, recorder, routes, frame, app reading it, deep links | App gaps after phase 7a (ISS-0365) |
| 2026-12-23 | 1.1 | Kind `integration` | A sign-in at a connected service can end while nobody looks (PAI-PLG-019) |
| 2026-12-23 | 1.2 | Kind `schedule` | Nobody watches a scheduled skill (PAI-ORCH-023) |

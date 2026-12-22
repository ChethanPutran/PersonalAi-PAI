# Push Notifications

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-007 |
| Title | Push notifications (Firebase Cloud Messaging) and device push tokens |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (no dedicated tests; not run against FCM) |
| Owner | Communication |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [file_transfer_relay.md](file_transfer_relay.md), [01 scheduled actions](../01_orchestration/task_scheduler/scheduled_actions.md), [message_protocol.md](message_protocol.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/notifications/{push_service,push_models}.py`, `src/pai/watch/notifier.py` (`PushNotifier`), `src/pai/api/routes/push_tokens.py`, `src/pai/app_context.py:276,347-374`, `frontend/lib/notifications/push_service.dart`, `docs/installation/configuration-and-secrets.md:83` |

## 2. Problem Statement

When the app is closed the user still needs to hear that a transfer arrived, a watched job finished or a schedule fired. A WebSocket cannot reach a sleeping phone; FCM can.

## 3. Goals and Non-Goals

### Goals
- A fail-soft sender: no credentials means log-only, never a start-up failure.
- Per-device tokens stored per user; one notification reaches every device of the user that has a token.

### Non-Goals
- In-app (live) notifications: those are WebSocket/SSE frames (`transfer.progress`, task events: [sse_streaming.md](sse_streaming.md)).
- Notification preferences, quiet hours, delivery receipts, topic subscriptions (none exist).

## 4. Current Implementation

- `PushService` (`push_service.py:18`) wraps `firebase-admin`. It initialises from the path in `FIREBASE_CREDENTIALS` (env, not `config.yaml`); missing or unreadable file or init failure leaves `enabled == False` and logs a warning; `send` then returns 0. `send(tokens, title, body, data, high_priority=True)` builds one `MulticastMessage` (data values stringified, Android channel `pai_reminders`, APNs priority 10/5), runs the blocking `send_each_for_multicast` in a thread, returns the success count, and swallows exceptions (logged, 0).
- `PushTokenModel` table `push_tokens` (`push_models.py`): id, `device_id` (FK cascade), `user_id` (FK cascade), unique `token` (<= 512), `platform` (`android|ios`), `created_at`, `last_seen_at`.
- `PushTokenRepository.upsert` matches by token: an existing token is **re-assigned** to the caller's device and user; `get_for_device`, `delete_token` (by token only).
- Routes (`push_tokens.py`, mounted at `/api/v1/devices`): `POST /{device_id}/push-token {token, platform}` (caller must own the device; unknown -> 404, someone else's -> 403 "Not your device"); `DELETE /{device_id}/push-token?token=` (ownership of the device checked; the deletion itself filters on the token alone).
- `PushNotifier.notify(user_id, title, body, data)` (`watch/notifier.py`): lists the user's devices, collects their tokens (deduplicated), calls `PushService.send`. No tokens or push disabled: INFO log only. It is injected into `WatchService`, `TransferService` and a third service wired at `app_context.py:347` (schedule/agent notifications; not traced further).
- Who sends: transfer done/failed/expired (title with the file name; body is the transfer summary, which includes device names and the saved path), watcher finished/failed/stuck/lost, scheduled-action notifications.

## 5. Status with evidence

Implemented by reading. No unit test covers `PushService`, `PushTokenRepository` or the push-token routes (`grep tests/`: only `tests/server/test_account_and_remote_access_api.py` and `tests/observability/test_redaction_rules.py` mention push tokens incidentally); no test run was possible against FCM. The app-side registration (`frontend/lib/notifications/push_service.dart`) was not run.

## 6. Known Limitations and Findings

1. **No tests** (gap, Low).
2. **Token re-assignment on upsert (Low, needs verification).** `upsert` rewrites `device_id`/`user_id` of an existing token row to whoever registers it. A user who learns another user's FCM token string could register it to their own device and start receiving that user's push titles and bodies (transfer file names, watch results). FCM tokens are not secrets published anywhere, so exploitation needs a token leak; the fix is to refuse (or require the same user) when the token exists under another user.
3. **Unregister is not scoped to the owner's token rows**: `DELETE` checks that the caller owns the URL's device but deletes by token value alone (`push_service.py` `delete_token`), so a caller can delete a token registered to someone else's device if they know it (Low, same precondition).
4. `POST /{device_id}/push-token` returns 403 "Not your device" for someone else's device and 404 for a missing one, revealing that an id exists (same pattern as ISS-0021); and the response echoes the token back.
5. The notification body carries file names and device names to the FCM service (third party); there is no switch to send generic text only (design choice to confirm).
6. Dead tokens are never pruned: `send_each_for_multicast` results (invalid/unregistered tokens) are not inspected, so stale tokens accumulate until the device unregisters.
7. `firebase-admin` credentials come only from the environment, outside the config schema (so not shown in the admin Settings editor; consistent with "secrets stay in `.env`").
8. **Fixed (ISS-0222): push stayed disabled in Docker.** `FIREBASE_CREDENTIALS` in `.env` is a HOST path, but the backend runs in a container that did not mount the file, so `PushService` logged "FCM disabled" on every start. Both compose files now bind-mount `${FIREBASE_CREDENTIALS:-/dev/null}` read-only at `/run/secrets/pai_sak.json` (`create_host_path: false`, so a wrong path fails at `up`) and give the container `FIREBASE_CREDENTIALS=/run/secrets/pai_sak.json` (empty when unset = push disabled). The user only sets the host path in `.env`. Proof: after recreating `pai-backend` the log shows `FCM initialized from /run/secrets/pai_sak.json`; no automated test (compose wiring).

**Duplicate suppression (ISS-0263).** `pai.notifications.push_service.collapse_key` names an event by its `type`, first subject id
(`task_id`, `schedule_id`, `watch_id`, `plan_id`, `request_id`), `status`, title and body. `send` does not push the same key to the same
tokens again within `dedup_window` (60 s); it answers the count already delivered so a caller does not fall back to another channel and
send it twice. A failed send is not remembered. The key (hashed) is also the Android `collapse_key` and APNs `apns-collapse-id`, so a
phone that was offline shows only the latest of a kind. In-memory per process (a restart forgets it). Tests:
`tests/notifications/test_push_dedup.py`.

## 7. Tests

None dedicated. Related: `tests/server/test_account_and_remote_access_api.py` (touches device deletion and tokens), `tests/transfer/test_transfer_service.py` (uses a fake notifier).

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-12 | 1.1 | Compose mounts the Firebase credentials file into the backend container | ISS-0222: push disabled in Docker |
| 2026-12-13 | 1.2 | `PushService.send` de-duplicates and sets a collapse key | ISS-0263 |

## Change 2026-12-22 (low-severity batch)

ISS-0113: a push token registered to one account is never moved to another (409) and delete is scoped to the caller's user and device. Test: `tests/notifications/test_push_token_ownership.py`.

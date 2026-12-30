# Voice Call That Outlives Its Screen

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-012 |
| Title | Voice call kept running behind a floating bubble, in the app and over other apps |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Implementation status | Implemented (app); Android service and bubble over other apps compiled, not run on a device; web: limitation |
| Owner | Frontend |
| Created / Updated | 2026-12-17 / 2026-12-30 |
| Version | 1.1 |
| Related Documents | [Realtime Voice Pipeline](../10_llm_and_voice/voice_pipeline.md) (PAI-LLM-004, live captions ISS-0387), [UI Redesign](ui_redesign.md) (PAI-FE-011), [Android Native Audit](android_native_audit.md) (PAI-FE-006) |
| Related ADRs | none |
| Implementation References | `frontend/lib/services/voice/voice_call.dart`, `frontend/lib/ui/voice/voice_call_bubble.dart`, `frontend/lib/ui/voice/voice_approval_prompts.dart`, `frontend/lib/tasks/confirmation_service.dart`, `frontend/lib/ui/voice/voice_screen.dart`, `frontend/lib/app.dart`, `frontend/lib/services/voice/wake/wake_word_controller.dart`, `frontend/android/app/src/main/kotlin/com/example/pai_mobile/voice/VoiceCallService.kt`, `.../voice/VoiceApprovalPopup.kt`, `frontend/android/app/src/main/kotlin/com/example/pai_mobile/MainActivity.kt`, `frontend/android/app/src/main/AndroidManifest.xml` |

## 2. Problem Statement

A voice conversation lived inside the voice screen: its `VoiceController` was created in the screen's `initState` and
disposed in its `dispose`, so going back, tapping the close chevron or switching away ended the call. With the app in the
background Android cut the microphone too. The user asked for a call-app behaviour: leaving the voice screen (or the app)
keeps the conversation, a floating bubble shows it above other screens, and tapping the bubble returns to the voice screen.

## 3. Goals and Non-Goals

Goals:
- Leaving the voice screen (back, the chevron, a tab) keeps the call; only End stops it and releases the microphone and
  the socket.
- A draggable floating bubble above every app screen while the call runs and its screen is not showing: the state by
  colour and level, the newest caption line, tap to return, a cross to end. Both looks.
- With the app in the background on Android: the call keeps listening and speaking (foreground service of type
  microphone), an ongoing notification (state and newest caption, tap to return, End) and, if the user allowed
  "Display over other apps", a bubble over other apps.
- Ask for the overlay permission only when first needed (the first time a call is left), with an explanation, once.

Non-goals:
- A web voice call that survives leaving the chat page (see Known Limitations).
- Accepting anything spoken as an approval (unchanged: risky actions still ask on screen, `Origin.VOICE`).

## 4. Design

**Ownership.** `VoiceCall` (a `ChangeNotifier`, one per app, created in `_PaiAppState`) holds the running
`VoiceController`. `VoiceScreen.open` finds it through `VoiceCallScope` (an `InheritedNotifier` placed by
`MaterialApp.builder`, above the navigator). The screen reports itself (`screenShown` in `initState`, before `begin`, and
`screenHidden` in `dispose`); `begin(create)` starts a call or returns the running one, so a second Talk returns to the
same conversation. Without a `VoiceCall` (tests, embedding) the screen owns its controller and leaving ends the call,
exactly as before.

**Leaving and ending.** The chevron and system back call `_leave` (pop; the call goes on). End calls `VoiceCall.end`:
background service stopped, controller stopped (microphone, socket, player) and disposed. A session the server ended on
its own (fatal error, idle timeout) while no screen shows it ends the call, so no dead bubble stays. Signing out ends it.

**In-app bubble.** `VoiceCallBubbleLayer` (in `MaterialApp.builder`, so above every route) shows when
`call.active && !call.screenVisible`. 60 px, draggable, snaps to the nearer side, clears the tab bar and safe areas; colour
by phase (green listening, blue speaking, sky thinking, amber muted, red failed), rings follow the voice level, the newest
caption beside it (on the side away from the edge; hidden while dragging). The HUD look draws a ring in the phase colour on
a raised disc. The layer is a transparent `Material` so touches outside the bubble reach the screen below.

**Notifications to listeners** from `initState` / `dispose` run during a build, so `VoiceCall` defers them to the end of
the frame (`_changed`).

**Wake word.** While a call is active the wake-word detector stays off (`WakeWordController.setCallActive`): before, it
restarted when the voice screen popped, which now would compete with the running call for the microphone.

**Android background.** `VoiceCallService` (foreground service, type microphone, `pai/voice_call` channel) is started
by `begin` while the app is visible (Android refuses a microphone service started from the background). It keeps the
Flutter engine and the microphone alive and shows "Voice call with PAI" with the state and newest caption
(`VoiceCall.statusText`), tap = open the app on the voice screen (`EXTRA_OPEN_VOICE`, handled in
`MainActivity.onNewIntent`), End = `end` to Flutter and stop. When the app goes to the background (`paused` / `hidden`)
the call asks for the bubble over other apps (`showBubble`; nothing happens without `Settings.canDrawOverlays`); back in
front it is removed. The native bubble is a 60 dp disc in the phase colour with a red cross, draggable, a touch that did
not move opens the app. If the overlay permission is missing and the accessibility panel (PaiOverlay) is on, the call is
shown there instead (`OverlayController.showVoice`, End wired to `VoiceCall.end`).

**Permission ask.** On Android, the first time a call is left with the permission missing, `VoiceScreen` shows one
dialog ("Keep the call bubble over other apps?", Not now / Open settings → `ACTION_MANAGE_OVERLAY_PERMISSION`) and
stores `pai.voice.overlay_asked`; it never asks again. Declining leaves the notification.

**Approvals of the call (ISS-0508).** The voice socket already sent `approval.requested` / `approval.resolved`; the app
dropped them as unknown events. `VoiceController.approvals` now keeps the open questions and `VoiceApprovalPrompts` (one per
sign-in, made in `app.dart`) asks them where the user is:
- App in front: the shared approval dialog above any screen. It closes by itself when the question is answered elsewhere
  (`answeredElsewhere`). In the HUD look the chat leaves its own dialog out while a call of the same chat runs.
- App in the background, Android: `VoiceApprovalPopup` over other apps with the question, the masked details, the warning
  about untrusted text, and Open PAI / Deny / Allow once. Wider scopes are chosen in the app only. The tap goes to Flutter,
  which checks that the server still waits for that task and answers through the tasks API; a refusal is shown in the
  pop-up. Without "Display over other apps", or with the phone locked, a high-priority notification opens PAI instead.
- The accessibility panel leaves out the task the pop-up is asking about (`OverlayController.askedElsewhere`).
- After a reconnect the waiting tasks of the chat are looked up, because the server does not repeat a question.

**The chat's own prompt** was missed for the same reason: its socket was never reopened after it dropped (the app in the
background). `ConfirmationService` now reconnects (1 s, doubling to 30 s), looks up what waits on each connect and when the
app returns, and clears a question answered elsewhere.

**Caption over other apps.** The native bubble has the newest caption beside it (two lines, towards the middle of the
screen, hidden while dragged, tap opens PAI), like the bubble in the app.

**Say steps aloud.** First switch of the voice screen's settings (the sliders button, now "Voice settings"), and in the web
Settings. Besides the steps, the server says that an approval is still waiting after `voice.approval_reminder_seconds` (10,
0 = never), then after twice as long, three times at most. The sentence is fixed (`approval_reminder_text`): what is being
approved stays on the screen.

## 5. Security

- Nothing new reaches the server; the call is the same `WS /voice/stream` session. Voice still never approves: the
  spoken reminder only points to the screen, and every answer is a tap that the server checks again.
- The approval pop-up shows the server's masked summary only. An agent cannot press it: the accessibility service refuses
  gestures on the call's windows (`VoiceCallService.coversPoint`). A tap through another window lying on top is ignored
  (`filterTouchesWhenObscured`), and the buttons do nothing for the first 0.7 s, so a tap meant for the app underneath
  approves nothing. The lock screen does not show what the notification is about.
- `SYSTEM_ALERT_WINDOW` is requested only after the explanation dialog and is optional. The overlay windows are not
  focusable. The caption shows the newest words of the call over other apps, as the notification always did.
- The microphone service runs only while a call the user started is active, and stops with it.

## 6. Error Handling

- Android refusing the foreground service: the call still runs while the app is open (`start` failure is swallowed and
  logged by the channel); the background will cut the microphone, as before.
- Missing plugin channel (tests, Linux): `NoVoiceCallBackground` / `MissingPluginException` ignored.
- A call that failed to start (no microphone permission, connection refused) stays on its screen with the error and does
  not start the service; leaving it ends it.

## 7. Testing

- `frontend/test/voice/voice_call_test.dart`: one call per app, survives its screen, End releases microphone and socket,
  notification End / tap, lifecycle shows / hides the bubble over other apps, status text, a server-ended session ends the
  call.
- `frontend/test/ui/voice_call_bubble_test.dart`: leaving keeps the call behind the bubble (quiet light / dark, HUD dark;
  goldens `voice_call_bubble_*`), tapping it returns to the same controller, its cross ends the call, End on the screen
  leaves no bubble, system back leaves the call running, touches outside the bubble reach the app, the overlay question is
  asked once.
- `frontend/test/voice/wake/wake_word_controller_test.dart`: the detector stays off during a call.
- Android: `flutter build apk --debug` compiles the service and the activity changes; not run on a device here.
- `frontend/test/voice/voice_approval_test.dart`: dialog above any screen in both looks, closed when answered elsewhere, the
  pop-up's Allow once / Deny sent once, stale and refused answers, moving between pop-up and dialog, look-up after a
  reconnect. `frontend/test/permissions/confirmation_service_test.dart`: the chat's look-up and `confirmation_resolved`.
- `tests/voice/test_approval_prompt.py`: the spoken reminder comes only with steps spoken, stops when answered, can be off.

## 8. Known Limitations

- **Web:** the web voice call lives in the chat page (`api/user/chat.html`); Home, Help and Settings are separate pages,
  so following a link ends the call (the page is unloaded, `pagehide`), and switching chats ends it because the call is
  bound to one chat session. A bubble that survives page loads would need the web pages to become one application; not
  done.
- **Not run on a phone:** the foreground service, the notification and the bubble over other apps were compiled, not
  exercised on a device. Android 14+ may also require the `FOREGROUND_SERVICE_MICROPHONE` type to be started only while
  the app is visible, which `begin` respects.
- Linux desktop has no background service: the call keeps running while the window is open (minimised included), with
  the in-app bubble.
- A question of a wake-word turn (no call) is still shown by the accessibility panel only.
- The spoken reminder is in English whatever the call's language, unless `approval_reminder_text` is changed.

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-17 | 1.0 | First version: `VoiceCall`, in-app bubble, Android `VoiceCallService` with notification and bubble over other apps, wake word off during a call | User request: leaving the voice screen stopped the call |
| 2026-12-30 | 1.1 | Approvals asked above any screen and over other apps, caption beside the native bubble, spoken approval reminder, "Say steps aloud" first in the voice settings | ISS-0508 |

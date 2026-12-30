# UI Redesign: Two Looks (Quiet and HUD)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-011 |
| Title | UI Redesign: Two Looks (Quiet and HUD) |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Implementation status | Partially Implemented (phases 1 to 6: every app screen with a board, the shared empty/error/loading states and the offline banner; web pages and admin panel remain; see section 8) |
| Owner | Frontend |
| Created / Updated | 2026-12-16 / 2026-12-17 |
| Version | 2.7 |
| Related Documents | [app_architecture.md](app_architecture.md), [testing_and_goldens.md](testing_and_goldens.md), [home_command_center.md](home_command_center.md), `feature-work/ui-redesign/` (audit and direction, local) |
| Related ADRs | none |
| Implementation References | `src/pai/appearance/`, `src/pai/api/routes/appearance.py`, `frontend/lib/appearance/`, `frontend/lib/ui/theme/pai_design.dart`, `frontend/lib/ui/theme/pai_quiet_theme.dart`, `frontend/lib/ui/theme/pai_motion.dart`, `src/pai/api/user/site.css` |

## 2. Problem Statement

The app works but reads as a prototype. An audit of every main screen (2026-12-16, phone and desktop renders) found that
everything is accented at once: uppercase Orbitron titles, cyan borders and corner brackets on every card, cyan primary
buttons repeated on every row. Nothing stands out, hierarchy is flat, developer vocabulary (`camera.capture`, cron strings,
`linux (x86_64)`) reaches users, and there is almost no interaction motion (one `AnimatedSwitcher` in the whole UI).

The owner asked for a full redesign but also wants to keep the sci-fi HUD look, with the backend choosing which one clients
use.

## 3. Goals and Non-Goals

Goals: a calm, modern "quiet" look as the default; the HUD look kept exactly as it was; one server setting that picks the
look for the Flutter app and the user web pages, changeable without a restart; shared widgets that render either look
from one set of tokens (no duplicated screens); motion tokens; then a screen-by-screen redesign (later phases).
Non-goals: per-user look choice (the dark/light switch stays per user); changing the admin panel; changing services,
models, API behaviour or authorization.

## 4. Current Implementation (audited 2026-12-16)

One theme (`ui/theme/`: `PaiColors`, `PaiSpacing`, `PaiRadii`, `PaiDurations`, a full Material 3 theme for dark and light)
and a HUD widget set (`HudPanel`, `HudAppBar`, `HudSectionHeader`, `StatusChip`, `GlowButton`, `HudIconButton`,
`HudBackground`, empty/error/skeleton states). Screens use it unevenly: 156 inline `TextStyle`s, 61 `fontSize` literals,
35 plain `Card`s next to 33 `HudPanel`s, 62 raw `Colors.*`. The web pages map `site.css` onto the admin tokens.

## 5. Proposed Design

- **Setting**: `appearance.look` (`AppLook` StrEnum `quiet` | `hud`, default `quiet`; `pai.config.models.appearance`).
  Reloadable (live group `appearance`): it is read from `PAIAppContext.running_settings` (`pai.appearance.current_look`),
  so the reload's own update of the running settings is the whole change. Admin Settings shows it as a dropdown.
- **API**: `GET /api/v1/appearance` -> `{"look": "quiet"}`, public (the sign-in screen needs it, no data).
- **Web pages**: `/`, `/chat`, `/account/settings`, `/account/help`, `/auth/login` get `data-look="<look>"` stamped on
  `<html>` when served (`pai.appearance.stamp_look`), so `site.css` styles them before any script runs. The quiet block of
  `site.css` uses the same colours as the app (checked by a test).
- **App**: `AppearanceService` (`lib/appearance/`) restores the stored look before the first frame, asks the server at
  start, on resume and after a server change, stores the answer (SharedPreferences `appearance.look`); an unknown value
  from a newer server is drawn as `quiet`; offline keeps the last look. `PaiTheme.dark/light(look:)` build the theme.
- **Design extension**: `PaiDesign` (a `ThemeExtension`, `context.design`) carries what differs between looks: surface
  steps (canvas, base, raised, overlay, sunken), hairlines, accent, radii, shadows, glass blur and three switches
  (`brackets`, `uppercaseLabels`, `ambientBackdrop`). Shared widgets read these values; none branch on the look's name.
  `context.pai` (palette) follows the look too.
- **Quiet look**: neutral blue-graphite surfaces in elevation steps, neutral hairlines, one cyan accent spent on the
  primary action, focus and live state; secondary (outline) buttons are neutral; Inter in sentence case
  (`PaiText.quiet`), Orbitron only for the wordmark; still backdrop (no grid, no per-frame repaint). Contrast: text,
  muted and faint text and the status colours are >= 4.5:1 on every surface they sit on (test).
- **HUD look**: the previous theme builder and widget code paths, unchanged.
- **Motion tokens** (`PaiMotion`): 90/160/240/360/520 ms, `standard` / `emphasized` / `exit` curves, 40 ms stagger capped
  at 8 items, press scale 0.97; `PaiMotion.of(context)` is false when the platform asks for reduced motion.

## 6. Design Alternatives

- Replace the HUD look entirely: rejected by the owner (keep both).
- A per-user look switch: not asked for; the server-wide setting keeps one brand per deployment. Can be added on top
  (the service already holds the look).
- Duplicate screens per look: rejected; one widget tree reading `PaiDesign` keeps behaviour identical in both looks.
- Theme chosen by a client-side flag only: rejected; the owner wants the backend to decide.

## 7. Implementation Plan

1. Setting, endpoint, page stamping, theme infrastructure, look-aware shared widgets, web quiet colours (this phase).
2. Component library (`PaiCard`, `PaiButton` variants, `PaiSection`, states, composer) and motion primitives; shell and
   navigation; Home and Assistant.
3. Activity, Devices, Capabilities.
4. Automations, Settings, Agents, Notes.
5. Remaining screens, web pages restyle, light-theme pass, goldens for both looks.

## 8. Implementation Status

Phase 2b, "mac-grade" rework (branch `feat/ui-mac-foundation`; replaces the first phase-2 look after the owner's review
"too basic", PR #452 closed): every app screen is drawn first as a mockup board on the Design canvas (desktop at
1280 x 800, phone at 390 x 844, light and dark, plus empty/loading/error, web and admin boards) and the app then matches
its board. One screen per feature adapts by width (phone < 720, tablet 720 to 1100, desktop >= 1100): list beside
detail on desktop, a drawer or a pushed page on the phone. This branch is the foundation plus Home and Assistant:
- Tokens: `PaiQuiet` and the quiet `PaiDesign` take the mockups' values (window/sidebar/soft surfaces, translucent
  selection, field and hairline tints, text levels, accent #2563EB with #87A9F4 as text on dark, radii 8/12/16, the
  mockups' shadow). New `PaiDesign` fields `accentText`, `sidebar`, `selection`, `field`, `grouped` (HUD gets
  equivalents). Inter ships as four static weights (`tool/gen_inter_weights.py`): Flutter draws a variable font at its
  default weight only, so 500/600 looked regular.
- Icons: `PaiIcon` draws the mockups' own 24-unit line icons (`PaiGlyphs`, generated by `tool/gen_pai_glyphs.py` from
  the boards' SVG paths; `parseSvgPath` handles the full path grammar), so app and mockup share one icon set.
- Building blocks (`ui/widgets/pai/pai_list.dart`): `PaiTile`, `PaiGroup`, `PaiRow`, `PaiSectionHeader`, `PaiLink`,
  `PaiPageHeader`, `PaiLargeTitle`, `PaiStatus`, `PaiMiniProgress`, `PaiPillButton`, `PaiIconButton`, `PaiAvatar`.
  44 px tap areas on phones only (a section link: 32 px, it sits on its header's text line).
- Navigation (`ui/shell/pai_quiet_shell.dart`): desktop sidebar (brand, search with Ctrl/Cmd K, groups
  Automate / Files / Manage / Developer, count badge, account menu with Settings and Sign out); tablet icon rail;
  phone tab bar (Home, Assistant, Activity, Devices, More) with a More page (account card, grouped rows, Help).
  Watches, Documents and Transfers became tabs.
- Home (`ui/home/home_quiet.dart`): greeting and a plain-language summary, the composer, suggestion cards (fill the
  box, never send), Running now (approval first, tinted, with Review) beside Devices; on the phone a large title, a
  "needs you" card and compact rows (state as a coloured subtitle, device at the right).
- Assistant (`ui/chat/chat_quiet.dart`): Chats list (today / earlier, search) beside the conversation on wide screens,
  in a drawer otherwise; header with voice and a More menu (new chat, delete); the user's text in an accent bubble with
  its files above; PAI's reply as plain text beside its mark, with a live plan card of the request's steps; the phone's
  one-line composer. While a reply is written the send button is **Stop** (both looks, as in the web chat): it cancels
  the reply stream, which closes the connection, and the server's `/chat/stream` then cancels the run (model call and
  tasks); the text so far stays, marked "(stopped)", and a stopped request is never re-sent through the plain POST
  fallback (`test/chat/chat_stop_test.dart`).
- Backdrop: the quiet look's window background is flat (`design.base`), as in every board; the dark one had an accent
  glow at the top, visible on every screen outside the shell (sign-in, Help, pushed pages) (ISS-0363).
- Checked against the boards side by side (`test/ui/quiet_mockup_test.dart` renders Home and Assistant with the
  mockups' sample data at both sizes, light and dark; goldens `test/goldens/quiet_*`).

- Board inventory: every board's visible text, labels and placeholders were listed and checked against the app
  (SavedPrompts, PhoneSavedPrompts, PhoneMore and ChatDrop included), so nothing on a board is silently missing:
  - Home toolbar: Saved prompts and a notifications bell (red dot while an approval waits; a panel with "Needs you",
    today's finished/failed requests and "Open Activity"), built from the tasks the app already loads.
  - Composer (Home and Assistant): attach (Home hands the draft to the Assistant and opens the file picker), the mic
    (dictation, or the voice screen where dictation is not available), the device chip, send or Stop. Attached files
    are chips inside the box (type badge, size, "Uploading..."), "N of 5 files", a placeholder that says what the
    files are for, and the dashed "Drop files to attach" frame. The chips leave the box as soon as the message is
    sent; the uploads are deleted after the reply, and put back if sending failed.
  - Home Running now: "step 2 of 3" with a progress bar and "starts after <step>" from the request's other steps; on
    the phone the state as a coloured subtitle, the device at the right and a progress bar.
  - More: counts beside rows ("2 working", "1 active"...), Help and "Developer test" under Support.
  - Saved prompts (`ui/home/saved_prompts_page.dart`): desktop page with "<- Home", saved prompts whose blanks are
    `{name}` chips with Delete, beside "Try asking"; phone large-title list with `[name]` blanks, swipe left to
    delete. The phone opens it from the composer's bookmark while the box is empty (the board has no other way in).
    The fill-in is a 460 px dialog (counter per blank, "Your request" preview, Use disabled until every blank is
    filled, "nothing runs until you send it") or a bottom sheet on phones.

Differences from the boards that are deliberate:
- The device chip lists the devices but only "Any device" can be chosen; PAI still picks the device (owner decision
  2026-12-16: keep the control, do not send a choice to the server yet).
- The plan card reads the stream's `plan` / `step` / `confirm` frames (`ChatStreamPlan`, `ChatStreamConfirm`,
  `RequestProgress.plan|confirm`): every step is listed before it runs (pending, "Next" on the phone), with its
  title, the plan's device in the header (desktop), the run time of a finished step (desktop) or the device that ran
  it (phone), and "Needs you" while it waits for approval. The chat list shows the newest message (`preview`) and a
  sent file its size. Per-step transfer progress ("66%") is not streamed.
- The account avatar shows initials from the sign-in e-mail (there is no display name yet).

Phase 3, Activity and approvals (branch `feat/ui-activity`, stacked on `feat/ui-board-gaps`), matched to the
Activity, TaskDetail, RequestTimeline, Approval boards and their phone versions:
- Page stacks per tab (`ui/shell/tab_navigator.dart`, quiet look only): a page a tab opens (task details, a
  request's timeline, saved prompts) is pushed on that tab's own `Navigator`, so the sidebar stays on desktop and the
  tab bar on phones, as on the boards. Only the visible tab answers the back gesture. Bottom sheets open on the app's
  navigator (`useRootNavigator: true`) so they still cover the window; dialogs already did.
- Activity (`ui/tasks/activity_quiet.dart`): filters with counts (All, Needs you, Running, Done, Failed) and search;
  rows grouped by day, ordered needs-you, running, paused, queued, done, failed; on desktop a 360 px pane with the
  selected task's goal, an inline approval (Approve once / Deny / "More choices…"), the request's steps, and
  Details / Timeline / Cancel. Phone: large title, chips with a red count, the approval as a card at the top,
  rows with step progress.
- Task details (`ui/tasks/task_detail_quiet.dart`): way back and controls in the header; state, retry count, title,
  capability, device and the request's goal; "What went wrong" with the hint, a ticking next-attempt line and
  technical details; parameters formatted (device ids by name) or raw; result or a dashed empty state; Overview,
  Timing, ids and "Open request timeline" beside them. Phone: the same as grouped lists under the task's tile.
- Request timeline (`ui/tasks/requests_quiet.dart`): requests beside the selected one (state, goal, "today 14:02 ·
  running for 1 m 20 s", next attempt, steps by stage with device, run time and state, live from the task feed);
  phone: a steps timeline with a retry chip, the request's facts, Pause / Cancel (Cancel stops every unfinished
  step of the request).
- Approval: the quiet dialog (desktop, page behind blurred) and sheet (phone) with risk, subject, untrusted-input
  warning and the allowed scopes; in the Assistant the approval is a card under the plan
  (`ui/plugins/permissions/quiet_approval_card.dart`): Approve once / Deny, "More choices…" for the dialog. Approving
  more than once is only ever chosen in the dialog. The HUD look keeps its dialog.

Differences from these boards that are deliberate or wait for data:
- "Asked from Pixel 8" and the request's Origin are not shown: a request does not record the device it came from.
- Step result summaries ("11 files found") are not shown in Activity: the task list carries no summary.
- The Activity list shows one row per task (the boards' sample has one task per request).

Phase 4, Devices and Capabilities (branch `feat/ui-devices`, stacked on `feat/ui-activity`), matched to the Devices,
Terminal, LiveLog, Capabilities, CapabilityConfig, PluginSettings, PluginTest and Permissions boards and their phone
versions. Every page opens inside its tab's page stack; every action calls the same methods as the HUD screen:
- Devices (`ui/devices/devices_quiet.dart`, `device/device_switches.dart`): devices beside the selected one with its
  facts and the owner's switches (remote install, remote use, terminal) as `PaiSwitch` rows; phone: grouped rows and
  a pushed device page.
- Terminal (`ui/terminal/terminal_quiet.dart`): the password card and the rules before a session; a dark terminal
  card with the status pill, the session clock ("ends after 15 min idle") and End; on phones a key row (Esc, Tab,
  Ctrl, Alt, arrows) and a command field.
- Live log (`ui/channels/log_tail_screen.dart`, `start_log_sheet.dart`): the lines (time, coloured level) with level
  filter, search (regex), wrap and copy; on wide screens the start form beside them to switch files; the form alone is
  a dialog on desktop and a page on phones.
- Capabilities (`ui/plugins/plugins_quiet.dart`): Installed / Available with search, the user's built-in plugins with
  their switches, one group per device, and the selected plugin beside the list (switch, capabilities with how they
  ask and their risk, Settings, Configure, Permissions, Test, Uninstall, install stage); phone: a pushed page.
- Capability configuration (`ui/plugins/capability_config_quiet.dart`): each capability as a row with its switch,
  opened in place to its parameters.
- Plugin settings (`ui/plugins/widgets/plugin_settings_form_quiet.dart`): switches as rows, folder lists as rows with
  an add field, "never touch" lists as tags, Reset per field; Save sends only the changes.
- Plugin test (`ui/plugins/plugin_test_quiet.dart`): device, plugin and capability pickers, the parameters as labelled
  fields ("required" in red), Run, and the result (status, time, where it ran, output with Copy) beside them or, on
  phones, under them in a dark box. Running keeps the HUD path (server permission check, approval when asked).
- Permissions (`ui/plugins/permissions/permissions_quiet.dart`): one card per plugin, a row per remembered approval
  with what it is pinned to ("command: git status"), its scope, when it ends, how often it was used, and Revoke
  (asked first, put back if the server refuses); phone: search and the board's short rows.
- The search glyph's handle now sits on the circle (it pointed outside the icon box); all quiet goldens were redrawn.

Differences from these boards that are deliberate or wait for data:
- Terminal: the board shows the password card next to a live session; the app shows the card only while no session
  runs.
- Capabilities (phone) has no "Test a capability" row: the tester opens from a plugin's page. Built-in plugins'
  subtitles are the first sentence of their description. A local install shows "Installing" without a stage (only
  remote installs report stages).
- Capability configuration on phones opens a capability in place instead of the board's two-level layout.
- Plugin test: "Ask the planner instead" and "Open the trace" are not shown (a direct run has no planner request and
  no trace link); a Permissions button takes the first one's place. The phone's Back reads "Back", not "More".
- Permissions (phone): rows show the capability id and its pinned value, not the board's plain names ("Read files",
  "In ~/Documents"): grants carry no such wording yet.

Phases 5 and 6, the remaining app screens and the states (branch `feat/ui-automate`), matched to the Agents,
StartAgent, Automations, AutomationHistory, Watches, Notes, Documents, Transfers, Settings, Help, SignIn, PhoneVoice,
TestTask and StatesEmpty / StatesError / StatesLoading boards (phone versions too):
- Agents (`ui/agents/agents_quiet.dart`, `agent_detail_quiet.dart`, `start_agent_quiet.dart`): agents beside the
  selected one's transcript (tool calls, its question, result), Pause / Stop; start dialog with the tool preview.
- Automations (`ui/schedules/schedules_quiet.dart`, `schedule_history_quiet.dart`): automations beside the selected
  one (when, repeat, device, approval to run on its own), recent runs; history with runs by day. Editing still opens
  the existing editor (consent and preflight unchanged).
- Watches (`ui/watches/watches_quiet.dart`): jobs beside the selected one (state, running for, device, what it
  watches, the device's last report, live log).
- Notes (`ui/notes/notes_quiet.dart`): notes beside the open note, edited in place and saved shortly after typing
  stops; the "turned off" page keeps its switch. Documents (`ui/documents/documents_quiet.dart`): a table beside the
  selected file (size, search index, passages), drag-and-drop upload, "Ask about it" (fills the Assistant's box,
  `ChatHandoff.fill`) and "Summarize" (sends the request). Transfers (`ui/transfers/transfers_quiet.dart`): live and
  past transfers beside the send form.
- Settings (`ui/profile/profile_quiet.dart`, `account_sections_quiet.dart`): sections beside the list (About you,
  Personalization, Appearance, Devices, Wake word, PAI server, Cloud server, Password, Sign out). Help
  (`ui/help/help_quiet.dart`): topics, common questions, search. Sign in (`ui/auth/login_quiet.dart`): sign in and
  create account with the server row. Voice (`ui/voice/voice_quiet.dart`): the heard words over a calm orb. Test task
  (`ui/tasks/test_task_quiet.dart`). Start-up screen (`ui/shell/boot_screen_quiet.dart`, no board).
- States (phase 6): `HudEmptyState`, `HudErrorState` and `HudSkeletonList` render the quiet way in the quiet look
  (soft tile, plain title and message, one action; errors fold the technical reason behind Details; skeleton rows
  shaped like the lists), so every screen using them follows. `QuietOfflineBanner` (`ui/shell/offline_banner.dart`)
  says when the app cannot reach the server ("Using saved data from 10:42", Retry) from the device connection's new
  `stateListenable` / `lastConnectedAt` / `retryNow`; it shows only after a first connect and after 3 s down.
  Devices shows the board's "Add another device" card while only this device exists, and skeleton rows while loading.

Differences from these boards that are deliberate or wait for data (details in the tests' comments):
- Agents: no device on a tool call, no answer buttons on a question, an indeterminate progress bar (no step total).
- Automations: "Run now" since 1.1 (`POST /schedules/{id}/run`); history counts only the runs loaded (50).
- Watches: no CPU / memory / progress bars and no "Tell me when" choices (not in the watch data); a watch is
  started by asking PAI, so there is no New watch button.
- Documents: no upload date, preview or page count (not in the upload list). Download is wired since 1.0.
- Settings: no settings search (Usage since 1.1); Appearance is Light / Dark (the setting is a yes/no).
- Transfers: Pause / Resume (desktop rows) and Pause all / Resume all (phone) since the transfer pause API (PAI-COM-004 4.5).
- Sign in: "Keep me signed in" added in 1.0. Voice: the desktop board was added in 1.0.
- States: the "usage limit reached", "run on another device instead" and "permission denied" cards are not built:
  the chat response carries no error code for the limit, a task cannot be moved to another device, and a denial is
  shown as a failed task with its hint.
- Not yet given a quiet design (they take the quiet colours): plugin install / update dialogs, the wake-word editor,
  the document search section, the accessible file picker, the agent recovery and generic confirm dialogs, the
  terminal password prompt from Agents.

Phase 7a, every remaining app board (branch `feat/ui-app-boards-complete`; version 1.0). The mockup was re-synced with
the live canvas (it had gained the Welcome, SignUp, ForgotPassword, ServerPicker, SignOut, Search and Notifications
boards and changed Home and SignIn) and a "Flows and dialogs" page was drawn for the dialogs and sub-pages that had no
board. With this, every app board (Desktop, Phone, states, Flows and dialogs) has a quiet screen; only the web and
admin boards remain (phases 7b and 8):
- Sign-in flow (`ui/auth/`): shared frame `auth_quiet_widgets.dart` (brand panel, fields card, server card). Sign in
  has the server card with Change, Show, "Keep me signed in" (desktop; unticked = this run only, nothing saved),
  Forgot password? and Create an account. Choose your server (`server_picker_screen.dart`: remembered addresses,
  `AppConfig.recentServers` max 5, the app's server switch, "Connect anyway" for a server that does not answer). Sign up
  (name saved as display name after the account exists). Reset your password (`forgot_password_screen.dart`): the
  admin-issued one-time code of PAI-SEC-013, no e-mail, `AuthService.resetPassword`. Welcome (`welcome_screen.dart`)
  once after an account is created on this device. Sign out asks first (`sign_out_dialog.dart`, dialog or sheet).
- Search (`ui/search/`): sidebar field or Ctrl/Cmd K opens it over the content (phone: Home header button, full page);
  tasks, notes, uploaded documents, devices and page names from what the app already loads; arrows, Enter, Esc. A
  result opens its tab, not the item itself.
- Notifications (`ui/notifications/`): built from the Home overview (approvals waiting, requests ended and devices
  gone offline in the last 24 h), New / Earlier by a "read" time kept on the device, Mark all read; the bell keeps a
  dot while something is new. There is no server-side notification history.
- Home: Saved prompts is a plain toolbar link, the composer's bookmark shows once something is typed; phone header has
  search, bell and avatar.
- Dialogs (`ui/widgets/pai/pai_dialog.dart`: a card over a blurred screen on desktop, a sheet on a phone): confirm
  dialogs (`confirmDestructive` eyebrow / cancel label), plugin install and update, the file chooser of Send a file,
  the terminal password prompt, agent recovery, a failed watch's last lines.
- Settings sub-pages and editors (`ui/widgets/pai/pai_form.dart` form parts): Password (new, `POST /account/password`,
  this device keeps a fresh token), Server, Wake word, Cloud server, document search card, the automation editor as a
  dialog (desktop) or sheet (phone), desktop Voice. Start-up and tablet Home already matched (goldens added).
- Documents: Download fetches `GET /documents/uploads/{id}/download` and saves through the system save dialog.

Phase 7c (branch `feat/notifications-history`, PAI-COM-011): the bell reads the server's notification feed (read state
on the server, live `notification` frames; an older server without it keeps the on-device building); choosing a search
result or a notification opens the exact item through `PaiLinks` (`core/pai_links.dart`): a task's page, the approval
dialog, the note open, the file selected, the device selected; search ends with "Search files on your devices", which
hands "Find files matching '<words>' on my devices" to the Assistant (`ChatHandoff.submit`, normal planning and
approvals). The HUD look ignores links (it opens the tab as before).

Differences kept on purpose in 1.0 (search now opens the exact item, phase 7c): no "Scan QR code" on the phone server picker (no scanner); Welcome steps explain,
they are not buttons (no pairing flow); search finds uploaded documents, not device folders, and opens the tab only;
Send a file's dialog lists files only on this device (from another device the path is typed, starting from its allowed folders: PAI-COM-004 4.6); agent recovery shows "Step N"
only; the install dialog's folder list is the shared settings form; the editor's "approve now" view after saving is
still HUD and it shows the parameter, catch-up and grace rows the board leaves out; no Usage section in Settings.

Closed after 1.0, usage, adding a device and QR codes (branch `feat/app-usage-pairing-qr`): Settings has a Usage
section (`ui/profile/usage_section.dart`: this month's model cost against the account's limit from `GET /account/usage`,
a bar, the reset date, plain words without a limit, a note when the limit is reached; on a phone a "Usage this month
$x of $y" row with a bar, as on PhoneSettings). The Welcome steps and Devices' "Add device" / "Add another device" open
an "Add a device" page (`ui/devices/add_device_page.dart`): install steps for a phone or tablet with the server address
(Copy) and its QR code (`qr_flutter`), and the device agent's commands for a Linux computer filled with this server and
account (never a password). The phone server picker has "Scan QR code" (`ui/auth/qr_scan.dart`, `mobile_scanner`,
Android and iOS only, behind the `QrScanner` seam); the scanned text goes through the same `ServerAddress.parse` and
connection check as a typed address. Still open: a one-time enrollment code on that page (the server mints enrollment
tokens only for a managed cloud server's pre-created device; an owner route would need a device record first).

Phase 7b, user web pages (branch `feat/web-quiet-pages`; settings and help are in "Phase 7b, settings and help" below): in the
quiet look the pages follow the WebHome, WebSignIn, WebSignUp, WebChat and WebApproval boards (desktop and phone),
compared side by side with board renders at 1280x800 and 390x844, light and dark. The HUD look is unchanged (its markup
is kept and hidden only in quiet; quiet-only markup carries `.q-only`, HUD-only `.hud-only`).
- `site.css` gains quiet tokens (`--sel`, `--field`, `--soft`, `--accent-text`, `--avatar`) and shared parts every user
  page reuses: site header `.qnav` (brand `.qbrand` / `.qtile`, links `.qlinks`, account pill `.qacct` + `.qav`),
  fields `.qlabel` / `.qfield`, buttons `.qbtn`, the centred auth card `.qpage` / `.qcard` / `.qmsg`.
- Home: site header, hero beside the sign-in card, "What PAI can do" cards with coloured icon tiles, status pill,
  "Forgot password?" link.
- Sign in / sign up (`GET /api/v1/auth/login`, `#register`): replaces the old page that only logged the token. It
  stores the token like the home page, starts the web device, sets the optional name through `PATCH /account/profile`
  after sign-up and opens the chat. Served `no-cache`.
- "Reset your password" (`GET /reset-password`, public, `reset.html`): email, admin-issued code, new password twice;
  posts `POST /api/v1/auth/reset-password` with the app's messages (400 wrong or expired code, 422 first validation
  message, 429 too many tries, ask for a new code). Linked from the home page and the sign-in page.
- Chat: site header with Chat selected, a title bar with the find button, accent user bubbles, a "PAI" label over
  replies, steps as a bordered card with monospaced rows, the composer as one card (input above, mic / Save / Send
  below); the approval dialog has a light blurred backdrop, a sentence-case risk pill, a code pill for the action,
  bordered parameter rows, radio-card scopes and an outlined Deny (side by side on phones too).
- Deliberate gaps: the sign-in button says "Sign in" (the board's "Login"); the chat sidebar keeps its profile /
  settings / sign-out footer on desktop (the board shows it on phones only); on phones the chat list stays a drawer
  behind the menu button instead of the board's stacked list above the conversation; the chat's step card keeps its
  existing text ("Done · 2 steps").
- One site header (ISS-0379): every user page with a header (home, chat, settings, help) has the marker
  `<!-- pai:site-header -->`, which `pai.api.user_pages.render_user_page` replaces with `user/site-header.html` (the
  page's own link selected with `aria-current="page"`, account menu or "Sign in" shown first by whether the page needs a
  sign-in). `/site-header.js` (`window.PaiSiteHeader`: `signedIn(profile)`, `signedOut(href)`, `onSignOut(fn)`) fills
  the avatar, name and email and closes the menu; each page keeps its own sign-out. One set of `.qnav` classes in
  `site.css` (the settings/help `.q-top` copy is gone); settings and help narrow it with `--qnav-max: 1120px`.

Phase 2 (first version) implemented (branch `feat/ui-components-shell-home`, superseded by 2b above):

Phase 2 implemented (branch `feat/ui-components-shell-home`, stacked on phase 1):
- Components in `ui/widgets/pai/`: `FadeSlideIn` (entrance with stagger, off under reduced motion), `PressScale`
  (press/hover feedback), `PaiComposer` (the request input: one raised surface, send button that lights up when there
  is text, accent focus ring; HUD keeps its row). `HudIconButton(filled:)` is a solid accent disc in the quiet look.
  Empty/error states keep their HUD form for now.
- Shell (quiet): glass bottom bar on phones; on tablets and desktop a scrollable sidebar with the wordmark,
  destinations grouped Do (top) / Automate / Manage / Developer (`PaiTab.group`), an animated selection pill, sign-out
  at the bottom; compact (icons + tooltips) on tablets. The HUD rail now scrolls when it does not fit (ISS-0362).
- Home (quiet): smaller orb, sentence-case headline, the composer as the one prominent element, suggestions that
  never truncate (a scrolling line on narrow screens), sections entering in a stagger.
- Assistant (quiet): empty state with suggestions, tinted user bubble / raised assistant bubble without coloured
  borders, the input inside one raised rounded surface.

Phase 1 implemented (branch `feat/ui-theme-variants`): everything in section 5. With `look: hud` every existing golden
screen renders pixel-identical to `main` (compared render to render, since the committed goldens are stale for the
Flutter version used). Screens themselves are not redesigned yet: in the quiet look they inherit the new theme and shared
widgets, but their own inline styles (Orbitron hero text, cyan install buttons, technical ids) remain until phases 2 to 5.

### Phase 7b, settings and help

Branch `feat/web-quiet-settings-help` (boards WebSettings, WebSettingsPhone, WebHelp, WebHelpPhone). Both user web
pages are restyled only under `:root[data-look="quiet"]`; with `look: hud` they render pixel-identical to `main`
(compared render to render at 1440 and 390 wide, both themes). Shared: the site top bar (brand, Home / Chat / Help /
Settings with the current page marked, an account menu with sign-out) is markup in each page and CSS in one block
appended to `site.css` ("settings and help (phase 7b)"); it is hidden in the HUD look. Settings
(`api/user/settings.html`): the page title above a section list card (sparkle for Personalization, "Recent activity")
and the open section beside it, flat 14 px cards, 36 px fields and buttons, a violet avatar, the usage card as the
board words it (`42%` chip, "$4.20 of $10.00 used", "Resets on 1 January"; the HUD keeps its longer wording), the
cloud server and device cards in the same cards; on a phone the list card stacks above the section with 24 px margins
and the top bar scrolls sideways. Every id and behaviour the page script uses is kept. Help (`api/user/help.html`): a
coloured tile per card, typographic quotes on the example lines, a search that filters cards and questions (with a "no
match" line), the "How to talk to an agent" card and "Good to know" notes as a Questions list (first one open), and a
"Something missing?" row to Settings > Plugins; the account menu is filled in the browser from the stored settings
token, and the HUD's agent card and notes stay for the HUD look. Kept on purpose: the board's phone top bar wraps the
links under each other, the page scrolls them in one row instead.

### Phase 8a, admin panel foundation

Branch `feat/admin-quiet-foundation` (boards AdminOverview, AdminSignIn, AdminForgotPassword, AdminSessionExpired,
AdminStateEmpty/Error/Loading, AdminAskAI, AdminDeleteUser, AdminRevokeDevice).

- **How the console learns the look.** `GET /api/v1/system/admin` stamps `data-look` on `<html>` from the running
  settings (`pai.appearance.stamp_look` + `current_look`), and `AdminStaticFiles` stamps every `*.html` it serves
  (`terminal.html`), so the quiet look never flashes the HUD and a settings reload applies on the next page load.
  Scripts ask `js/look.js` `isQuiet()` only where the board places things differently; colours and sizes never branch
  in JS.
- **One sheet.** `css/quiet.css`, loaded last, every selector under `html[data-look="quiet"]` (a test checks this), so
  the HUD sheets are untouched. Its first block is the quiet token set (light, and dark through
  `prefers-color-scheme`): `--q-win/--q-side/--q-card/--q-soft/--q-page/--q-field/--q-hover/--q-sel`, the HUD aliases
  re-pointed (`--text*`, `--line*`, `--ok/--warn/--danger/--info` and their `-soft`), the type scale in px
  (`--fs-*`, plus `--fs-cap`, `--fs-ui`, `--fs-auth`) and the spacing scale with the boards' half steps (`--s-px`,
  `--s-1h`, `--s-2h`, `--s-3h`, `--s-4h`, `--s-5h`, `--s-6h`, `--s-8`, `--s-9`); `test_type_scale` keeps every size and
  gap on a token.
- **Shell.** 224 px sidebar (accent tile, "PAI", an "Admin" badge; groups; 29 px rows; live counts as accent pills,
  totals as grey numbers), the account in the sidebar foot (avatar, e-mail over the environment, menu opening upwards),
  a 52 px top bar with the page title, one "Live" field holding the connection dot and the refresh interval ("Every
  5s", "Paused") and a plain refresh button. The page head shows only the description and the page's buttons (the
  title is in the top bar); content is at most 1120 px wide.
- **Shared classes restyled** (later views only need these): `.card`/`.card-head`/`.card-body` (12 px radius, no
  brackets), `.stat` with `.tone-<blue|violet|orange|teal|green|red|gray>` icon tiles, `.btn` (30 px, primary accent,
  danger solid red, an icon-only danger button stays a red glyph), `.chip` (tinted, capitalised), `table.data`,
  `.kv` and `.kv.rows` (the boards' ruled label | value list), `.field`/`.input`/`.select`/`.textarea` (filled
  32 px), `.tabs`/`.tab`, `.callout`, `.state` (tile, title, one line, one button), skeleton rows, `.dialog` (480 px
  card, `.dialog-head` with a `.q-mark` tile), toasts, the dropdown list, checkboxes, `.filter-chip`, `.linkish`.
  New helpers: `.q-mark` (32 px coloured icon tile; `.sm` 26, `.xs` 22), `.q-badge`, `.q-only` / `.hud-only` (markup
  for one look only).
- **Screens.** Sign-in card (accent tile, "Forgot password?"), "Reset admin password" (PAI sends no e-mail, so it says
  to ask another administrator for a one-time code and links the public `/reset-password` page from phase 7b; the board
  wording "Send reset link" is not used), "Your session expired" (quiet only: a card with "Sign in again" instead of a
  toast), the Overview (stat tiles, Jump to, Summary as ruled rows), Ask AI (a pill "Ask AI" button, the panel docked
  at the right under the top bar, the read-only note under the box), and the confirm dialog: `confirmDialog` takes
  `ic` (the tile icon) and `typeToConfirm` (the confirm button stays off until that text is typed; both looks). Delete
  user asks for the e-mail; the device dialog says what Delete does (the board's "Revoke" is the existing Delete).
- **Not built here.** Two-step verification (AdminTwoFactor): the backend has no second factor, so the board is not
  built (ISS-0369). The boards' Audit log, Alerts and Backups pages were built later (PAI-SEC-014, PAI-OBS-010, PAI-API-008).
  `terminal.html` carries the look but does not load `quiet.css` yet (AdminTerminal is a later piece).

**How to port an admin view (phases 8b+).** Render the board with a copy of `impl/mock_shot.sh` that uses its own temp
dir (`mock_shot_<you>.sh <Board> light|dark 1440 900 out.png`), run the isolated server in the quiet look
(`APPEARANCE__LOOK=quiet .venv/bin/python tests/admin/serve_isolated.py --port <p>`, register `admin@example.com`),
screenshot the view at 1440x900 in headless Chromium with `prefers-color-scheme` emulated light and dark (the
`tests/admin/browser/cdp.mjs` driver; Node 20 needs `--experimental-websocket`), and compare side by side
(`impl/sbs.py`). Put view rules in `quiet.css` under a comment naming the view; use the shared classes first, tokens
for every size and gap, `isQuiet()` only for placement, and keep every id the tests and `screenshots.mjs` use.

### Phase 8b (A2), admin Devices, Users, Usage, Resources, Wake words, Artifacts, Memory, Terminal

Branch `feat/admin-quiet-devices` (boards AdminDevices, AdminDeviceDetail, AdminTerminal, AdminUsers, AdminUsage,
AdminResources, AdminWakeWords, AdminArtifacts, AdminMemory). View rules are in `css/quiet_devices.css`, loaded after
`quiet.css` (every selector under `html[data-look="quiet"]`; the quiet-look test now checks every `quiet*.css` and that
only `quiet_*` sheets follow `quiet.css`). Pure helpers in `js/admin_quiet_model.js` (device tile, switch chips,
resource bars, AI-use bar, cloud-server line, limit parsing, avatar initials and colour, file tile) are node-tested
(`tests/admin/js/admin_quiet_model.test.mjs`).

- **Devices.** The list on the left, the selected device beside it (`#device-pane`: tile, name, id, status; ruled
  details; Open terminal / Delete device; owner switches as chips; CPU / memory / disk as bars over the existing charts;
  History). The first device is selected on load. Rows carry a tile per device type and "last seen" as a relative time.
  The HUD keeps its dialog (`openDetail(d, ctx)` without a host).
- **Device detail (AdminDeviceDetail).** Not a separate page: the same content is the pane beside the list (one place for
  it, and the list stays in view). Its "Revoke device" is the existing Delete.
- **Users.** Avatar, "Plugins n / m", an "AI use this month" bar (from `GET /system/users/usage`) and a "Cloud server"
  column (from `GET /servers/admin/all`); the selected account below the table: its plugins with Enable/Disable, its
  monthly AI limit (`PUT /system/users/{id}/usage-limit`, Clear = the default) and its cloud server (size, hours bar,
  monthly hours `PUT /servers/admin/{id}/hours-limit`, Stop, Delete). These routes existed; the panel did not use them
  before. The HUD keeps its plugins dialog.
- **Usage & Cost.** Credits beside the three figures, then Usage over time with a segmented window (Last 60 minutes /
  24 hours / 30 days), By role beside By model (column headers named), Prompt tokens by part beside Voice cost, then
  Models & prices, cost per goal and recent calls. Chart colours follow the board (completion a light accent, cost orange).
- **Resources.** Four figures a row (plain icons, small units), Database beside Providers, Voice beside Component
  health; label | value lists left-aligned.
- **Wake words.** Open | All as a segmented control, a tile per phrase, "open" in orange, actions right-aligned.
- **Artifacts.** A coloured file tile per name (by media type), "N files, X in all · Refreshes every 10 s", the expiry in
  orange under five minutes.
- **Memory.** Layer cards in one row; on Recalls the selected recall sits beside the list.
- **Terminal (`terminal.html`).** Now loads `quiet.css` and `quiet_devices.css`: a header with a dark tile, "Terminal ·
  device", "Opens in its own browser tab. Only your own devices.", the status chip, "Session N min · ends after 15 min
  without input" and Close session; the shell in a window frame with a caption (device · columns×rows); the note on what
  is kept under it. The wrappers are `display: contents` in the HUD, so its page is unchanged.
- **Deliberate differences.** The board draws the terminal inside the admin shell; it stays its own tab (xterm.js needs
  its own CSP). The board's top-bar controls (Create user, Open | All, the Memory account picker) stay in the page head
  (the shell is shared). The board's Audit log, Alerts and Backups rows were added later (ISS-0369). Phone-type icons use
  the generic device glyph (the icon set has no phone or server glyph).
### Phase 8c (A3), admin plugins, dev tools and settings

Branch `feat/admin-quiet-plugins` (boards AdminPlugins, AdminPluginDetail, AdminPluginLab, AdminLlmTest, AdminPlayground,
AdminCodeReview, AdminSettings). View rules are in `css/quiet_plugins.css`, loaded after `quiet.css` and scoped the same
way; `test_admin_quiet_look` now checks every `quiet*.css` sheet is loaded after the HUD sheets and only styles the quiet
look. The HUD markup and sheets are unchanged (every placement change is behind `isQuiet()`).

- **Plugins.** Each row has its family's tile (`js/plugins_model.js` `tileFor`, glyphs drawn by `js/plugin_mark.js`;
  extra tones `ink`, `sky`, `amber`), name over id, "built-in" / "server" for a backend plugin, and a chevron; the head
  shows "N plugins · M installs" on the right instead of a Refresh button (the top bar refreshes); a development server
  shows the board's "Development server" note.
- **Plugin page** (outside development; a development server opens the Plugin Lab as before). The row opens the
  plugin's own page in place, with the "Plugins › id" breadcrumb in the top bar: About (description, name, version,
  where it runs, capability count), and for a built-in plugin a Users card with each account's state and Enable / Disable
  (the existing admin `POST /system/users/{id}/plugins/{plugin}/toggle`), else a Devices card with the installations.
  The board's "Enabled for new users" and "Ask before each use" switches were not built at first (ISS-0372); they are now, in the About card, backed by the admin plugin policies ([PAI-PLG-017](../02_plugin_system/admin_plugin_policies.md)).
- **Plugin Lab.** A sheet docked on the right (820 px, full height) instead of a centred dialog, with the tile, the name,
  a "Plugin Lab · dev only" badge, "id · version · device types" and a close button; the tabs and panels are unchanged.
- **LLM Test, Playground, Code Review.** Card heads with a hairline under them; the button's note beside it. Playground
  puts Run a goal and the demos (2 x 2) beside the custom DAG; Code Review puts the form and the runs beside the findings,
  with a "No run selected" card until a run is opened.
- **Settings.** The section list is a plain column beside one card of ruled rows (name, key, description, default and
  badges on the left, the control on the right; LLM providers and routes keep the full width); search, Discard, Save and
  Reload sit in the top bar. Section names stay the schema's labels ("Llm providers"), not the board's hand-written ones.
### Phase 8b (A1), admin Observe views

Branch `feat/admin-quiet-traces` (boards AdminTraces, AdminTraceDetail, AdminGraph, AdminDags, AdminEvents, AdminRaw,
AdminActive, AdminTasks). Rules in the "A1" block at the end of `css/quiet.css`; pure helpers in
`js/quiet_views_model.js` (node test `tests/admin/js/quiet_views_model.test.mjs`); every view root carries `q-obs`
(plus `q-dags`, `q-events`, `q-raw`, `q-tasks`, `q-active`, `q-graph`) so the rules stay inside these views.

- **Traces** is two pages in the quiet look: a full-width table (status dot, goal over id and mode, user, "Today 21:14",
  duration, LLM calls, cost) under one filter bar (search over goal, id and user; All / Running / Completed / Failed
  segments driving the same `#filter-status`; user; "With errors only"), and a trace's own page (`#/traces/<id>`,
  breadcrumb back) with the status tile, the goal as title, one line ("Failed at step 3 of 4 · user · time"), Why did
  this fail? / Ask AI / graph / download, a six-cell strip (Status, Duration, Steps, LLM calls, Tokens, Cost) and
  Overview / Spans / Raw tabs. Overview sections are cards, Route and planner beside Memory. Raw (quiet only) is the
  summary and every event as JSON. The HUD keeps its three resizable panes. The list's LLM calls column needed a count:
  `TraceSummary.llm_calls` (llm.request events), rebuilt like the other totals from the stored events.
- **Graph**: compact request rows (dot, goal, id · time), a light dotted canvas with white nodes, and "Why did this
  fail?" (root cause, confidence, path, evidence, suggested fix, also considered, Ask AI / Open trace) and the node
  detail as cards in a column beside it.
- **Live DAGs**: light nodes, counts as coloured text, legend under the graph, zoom at the right, the node detail under
  the canvas.
- **Events, Raw JSON, Tasks, Active Tasks**: lower-case status pills, plain row icons, grey mono ids, "Today 19:42"
  times, numbered and coloured JSON with its size under it, "Showing the newest 200" under a full Tasks list.
- **Trace rows and the merged table** (ISS-0379): a row's line under the goal is `id · channel · device`
  (`TraceSummary.channel` / `device_id`, the list adds `device_name`; the id stays first). In the quiet look the trace
  overview's Tasks and Tool calls are one "Tasks and tool calls" table (Step, Capability, Device, Input, Output, Status,
  Time; a row opens its parameters, output, approval and "Open in spans"; `quiet_views_model.taskToolRows`,
  `css/quiet_traces.css`); the HUD keeps the two sections.
- **Not as drawn, on purpose.** The merged table's Device shows the device id shortened (a call records the id only).
  Raw JSON's Copy stays beside Refresh, not in the top bar. Graph and DAG nodes keep their size.
  The DAG minimap stays.

### Phase 8d, admin panel at phone and tablet width

Branch `fix/admin-quiet-narrow` (ISS-0374). Every admin view was screenshot in the quiet look at 390x844 and 768x1024
(light), after phases 8a to 8c had only been compared at 1440x900. The fixes are one sheet, `css/quiet_narrow.css`,
linked last and made only of `@media (max-width: ...)` blocks (a test checks both), so the wide layout and the HUD are
unchanged.

- **Page heads (phone).** The quiet page head never wrapped while the shell's phone rule gives the actions the whole
  row, so the description was squeezed to one word per line under the actions. The head now wraps: description on its
  own row, actions under it.
- **Tables (phone).** The shell turns tables into one card per row below 760 px, but the quiet cell height (40 px, 46 px
  on Plugins) and the narrow chevron column still applied, so multi-line cells overlapped the next row (Users) and a
  label was laid out one letter per line (Plugins "Details"). Cells now grow with their content and the labels use the
  quiet type, sentence case.
- **Trace page.** Phone: the title takes its own row and the buttons wrap under it; the six figures go two by two.
  Tablet: three by three, and Route and planner / Memory stack below 1000 px (side by side, each table was a few
  letters wide).
- Checked and left as they are: the sidebar becomes the drawer (phone) and the icon rail (tablet) as in the HUD; the
  confirm dialogs, Ask AI panel and Plugin Lab sheet fit the screen; wide tables scroll inside `.table-wrap` on a
  tablet.

### Phase 8e, admin Audit log

Branch `feat/admin-audit-log` (board AdminAudit), the read side and route in [PAI-SEC-014](../08_security/admin_audit_log_screen.md).
Sidebar Manage > Audit log (after Settings, icon `clipboard`); `js/views/audit.js`, pure helpers in `js/audit_model.js`
(node test `tests/admin/js/audit_model.test.mjs`), quiet rules in `css/quiet_audit.css` (every class starts `au-`),
HUD layout rules at the end of `views.css`.

- As drawn: Export in the top bar, the subtitle, pill segments All / Users / Devices / Plugins / Settings, one card with
  When ("Today 14:52") / Who / Action (bold) / Target ("web_search for priya@example.com").
- Added: Access and Runs segments (approvals, denials, terminals; executions and schedules) so nothing recorded is
  hidden; a count on each segment; search, an outcome select and "Show routine checks"; Newer / Older paging; a row opens
  its details; a denied row carries a "denied" pill; the note under the table saying how long events
  are kept (the log is in the main database since ISS-0010 was closed; the first version said a restart cleared it). Below 760 px the rows use the shared one-card-per-row phone pattern.
- Alerts (PAI-OBS-010), two-step verification (PAI-SEC-015) and Backups (PAI-API-008) were built afterwards (ISS-0369 closed).

## 9. Testing and Validation

- Backend: `.venv/bin/python -m pytest tests/server/test_appearance_api.py tests/admin/test_reload.py tests/admin/test_theme_tokens.py -q`
  (setting, default, unknown value, public endpoint, page stamping, live reload, web/app colour parity).
- Activity phase: `flutter test test/ui/quiet_activity_test.dart test/ui/quiet_task_detail_test.dart
  test/ui/quiet_requests_test.dart test/permissions/quiet_approval_test.dart` (boards' sample data at both sizes,
  light and dark, plus approve once / deny, filters, pause / cancel, opening a task inside the tab and back).
- Devices phase: `flutter test test/ui/quiet_devices_test.dart test/ui/quiet_terminal_test.dart
  test/ui/quiet_live_log_test.dart test/ui/quiet_capabilities_test.dart test/ui/quiet_capability_config_test.dart
  test/ui/quiet_plugin_settings_test.dart test/ui/quiet_plugin_test_test.dart test/ui/quiet_permissions_test.dart`
  (boards' sample data at both sizes, light and dark, plus switches, sessions, log filters, install/enable, saving
  only changes, Run and Copy, Revoke asked first).
- Phases 5 and 6: `flutter test test/ui/quiet_agents_test.dart test/ui/quiet_watches_test.dart
  test/ui/quiet_automations_test.dart test/ui/quiet_automation_history_test.dart test/ui/quiet_test_task_test.dart
  test/ui/quiet_notes_test.dart test/ui/quiet_documents_test.dart test/ui/quiet_transfers_test.dart
  test/ui/quiet_settings_test.dart test/ui/quiet_help_test.dart test/ui/quiet_sign_in_test.dart
  test/ui/quiet_voice_test.dart test/ui/quiet_states_test.dart test/ui/quiet_boot_test.dart`.
- Phase 7a: `flutter test test/ui/quiet_auth_screens_test.dart test/ui/quiet_search_test.dart
  test/ui/quiet_notifications_test.dart test/ui/quiet_flows_dialogs_test.dart test/ui/quiet_settings_pages_test.dart
  test/ui/quiet_document_search_test.dart test/ui/quiet_automation_editor_test.dart test/ui/quiet_documents_test.dart`.
- Phase 7b, settings and help: `.venv/bin/python -m pytest tests/server/test_web_quiet_settings_help.py -q` (quiet top
  bar and title, every scripted id kept in both looks, quiet rules scoped to the look, help tiles / questions / search,
  the HUD notes answered by the questions, the `site.css` block appended once).
- Mockup match: `flutter test test/ui/quiet_mockup_test.dart test/ui/quiet_shell_test.dart test/ui/saved_prompts_page_test.dart
  test/chat/chat_stop_test.dart test/chat/chat_attach_test.dart` (Home, Assistant and Saved prompts, wired as `app.dart`
  wires them, at
  1280 x 800 and 390 x 844, light and dark, against goldens; sidebar groups, search, account menu, badge, tablet rail,
  phone tab bar and More page).
- Phase 7b, home / sign in / chat / reset: `.venv/bin/python -m pytest tests/server/test_web_quiet_pages.py
  tests/server/test_appearance_api.py tests/server/test_web_approval_dialog.py -q`.
- Phase 7c: `flutter test test/ui/quiet_links_test.dart test/ui/quiet_notifications_test.dart`.
- App: `flutter test test/appearance test/ui/looks_test.dart` (parsing, service restore/refresh/offline, theme per look,
  contrast, every main screen built in both looks, dark and light, with no exception; the shell in both looks at phone,
  tablet and desktop sizes with every destination reachable).

## 10. Known Limitations and Future Work

- The app picks up a changed look on its next start, resume or server change, not instantly.
- Screens still contain HUD-specific inline styles until their phase.
- The HUD goldens were regenerated on 2026-12-16 for the current Flutter version (28 images in `screens_golden_test`,
  `tasks_goldens_test`, `schedules_golden_test`, `markdown_golden_test` and the permissions tests); the whole suite,
  goldens included, passes on `main`.
- The test renderer draws blurred shadows as flat bands, so the quiet goldens show a hard edge under raised cards that
  the running app does not.
- Admin charts (ISS-0384): in the quiet look `js/charts.js` draws the boards' charts (`css/quiet_charts.css`): bars as
  flex columns on one baseline with no y axis, the top segment rounded, three x labels (first, middle, last), title left
  and legend right above; lines as polylines between three solid gridlines with the top value and zero on the left, the
  hover text on full-height strips. Resources draws its process chart with `normalizedLineChart` (each series on its own
  scale, the first one's max/min labelled), sparklines without an area and the task status as a 12 px rounded bar. The
  HUD output is byte-identical to the snapshot in `tests/admin/js/fixtures/charts_hud_snapshot.json`. `dom.morph` now
  copies a `style` attribute through `style.cssText` (the CSP refuses `setAttribute('style')`), so live refreshes keep
  bar and meter sizes.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-17 | 2.7 | Fix: admin Devices matches the AdminDevices / AdminDeviceDetail boards: the selected device in a full-height column (meters, one line of figures, 24-bar CPU chart, history figures and strip; `#/devices/<id>` keeps the choice, a connected device is picked first), the device's own page `#/devices/<id>/page` (About, Running here, large charts, history); figures update live in both looks (ISS-0386). |
| 2026-12-16 | 0.1 | Audit, direction, phase 1 (look setting and theme infrastructure). |
| 2026-12-17 | 2.6 | Chat shows the rolling summary at work in both looks (app and web): "Compacting earlier messages…" row, "Earlier messages summarized · N messages" divider with its explanation, a muted line when a fold fails (PAI-MEM-008 UI status). |
| 2026-12-17 | 2.5 | Goldens: the two `quiet send_file desktop` images now show the "Home" crumb from #474 (ISS-0383). CI skips goldens (`PAI_SKIP_GOLDENS=1`), so a PR that changes a shared widget must run the full `flutter test` locally to catch other tests' images. |
| 2026-12-17 | 2.4 | Fix: the admin Events log can be sorted (Time and Type header buttons, ascending/descending, `aria-sort`, keyboard; default newest first), its text filter also searches older events on the server (`/admin/events/history?text=`, debounced) and says how many older matches it found, and every admin `table.data` gets click-to-sort headers (`js/table_sort.js`: numbers, durations, sizes and the console's time formats compared as values, empty cells last, detail rows kept with their row, the order kept across polling repaints; Actions/Details columns not sortable; phone cell labels without the arrow). Same in both looks (ISS-0382). |
| 2026-12-17 | 2.3 | Fix: chats can be renamed and deleted in both looks: quiet desktop rows show rename/delete icons on hover or keyboard focus and a right-click / long-press menu, phone rows have a more button, the desktop header menu has "Rename this chat", the phone conversation header has a more menu (Rename, Delete), HUD rows have rename next to delete; rename is a small dialog (Enter saves, Esc cancels, empty refused, trimmed, 256 characters like the server), delete asks first, deleting the open chat starts a new one, failures show a snackbar (ISS-0381). |
| 2026-12-17 | 2.2 | Fix: one site header for the user web pages (`site-header.html` + `site-header.js`, the settings/help `.q-top` copy removed), trace rows show channel and device (`TraceSummary.channel` / `device_id`, `device_name` in the list), and the quiet trace overview merges Tasks and Tool calls into one table (ISS-0379). |
| 2026-12-17 | 2.1 | Phase 8e: admin Audit log (board AdminAudit) over the in-memory audit log, with Export in the top bar, pill segments with counts (plus Access and Runs), search, outcome, routine checks, paging and the "kept in memory" note; `css/quiet_audit.css` ([PAI-SEC-014](../08_security/admin_audit_log_screen.md); ISS-0369 narrowed). |
| 2026-12-17 | 2.0 | Phase 8d: admin panel fixed at phone and tablet width in the quiet look (`css/quiet_narrow.css`: page heads wrap, phone table cards grow with their content, the trace page stacks; ISS-0374). |
| 2026-12-17 | 1.9 | Fix: Send a file chooses From (another device: typed path), its crumb starts at "Home", the phone's paused row is no longer cut off, and pausing on an older device is refused instead of failing the transfer (ISS-0373). |
| 2026-12-17 | 1.8 | Phase 8b (A1): admin Observe views in the quiet look (Traces list and trace page, Graph, Live DAGs, Events, Raw JSON, Tasks, Active Tasks); `TraceSummary.llm_calls`; HUD unchanged. |
| 2026-12-17 | 1.6 | Phase 8b (A2): admin Devices (selected device beside the list), Users (AI use, cloud server, limits below the table), Usage & Cost, Resources, Wake words, Artifacts, Memory and the Terminal page in the quiet look (`css/quiet_devices.css`); HUD unchanged. |
| 2026-12-17 | 1.7 | Phase 8c (A3): admin Plugins with tiles, the plugin page (About, Users with Enable/Disable, Devices), the Plugin Lab as a right-hand sheet, LLM Test, Playground and Code Review side by side, Settings as a section list beside ruled rows; HUD unchanged. |
| 2026-12-17 | 1.5 | Phase 8a: admin panel foundation in the quiet look (look stamped on the admin pages, `css/quiet.css`, shell, shared classes, sign-in, reset, session expired, overview, Ask AI, confirm dialogs); HUD unchanged. |
| 2026-12-17 | 1.4 | Fix: the Capabilities Available tab's rows open their plugin again (ISS-0366). |
| 2026-12-16 | 1.2 | Phase 7b, settings and help: the user Settings and Help web pages in the quiet look (top bar, section card, usage card, help tiles, search and questions); HUD unchanged. |
| 2026-12-16 | 0.2 | Phase 2: components, motion primitives, shell, Home, Assistant; rail overflow fixed (ISS-0362). |
| 2026-12-16 | 0.3 | Phase 2b: mockup-matched tokens, icons, building blocks, navigation, Home and Assistant. |
| 2026-12-16 | 0.4 | Stop button while a reply streams (both looks); flat quiet backdrop (ISS-0363). |
| 2026-12-16 | 0.6 | Plan card from the stream's plan/step/confirm frames (titles, devices, run times, pending and needs-you steps); chat previews; sent file sizes; web quiet palette and static Inter weights follow the app (theme parity tests). |
| 2026-12-16 | 0.7 | Phase 3: Activity, task details, request timeline, approval dialog/sheet and the chat's inline approval card; per-tab page stacks in the quiet look. |
| 2026-12-16 | 0.8 | Phase 4: Devices, Terminal, Live log, Capabilities, Capability configuration, Plugin settings, Plugin test and Permissions; search glyph fixed. |
| 2026-12-16 | 0.9 | Phases 5 and 6: Agents, Automations, Watches, Notes, Documents, Transfers, Settings, Help, Sign in, Voice, Test task, start-up screen; quiet empty/error/loading states and the offline banner. |
| 2026-12-16 | 1.1 | Settings > Usage, the "Add a device" page (Welcome, Devices) with the server's QR code, "Scan QR code" on the phone server picker. |
| 2026-12-16 | 1.0 | Every remaining app board: sign-in flow (server choice, sign up, admin-code password reset, welcome, sign out), search, notifications, Home re-matched, dialogs, settings sub-pages, automation editor, desktop voice, tablet Home; document download wired. |
| 2026-12-16 | 1.3 | Phase 7c: server notification feed in the bell, deep links from search and notifications, device file search row (ISS-0366). |
| 2026-12-17 | 1.5 | Phase 7b: user web pages in the quiet look (home, sign in / sign up, chat, approval dialog) and the web "Reset your password" page. |
| 2026-12-16 | 0.5 | Board inventory closed for Home, Assistant, More and Saved prompts: bell, attach/mic/device chip, file chips and drop frame, step progress, Saved prompts page and fill-in dialog/sheet; chips leave the box on send. |
| 2026-12-17 | 2.6 | Admin charts follow the boards in the quiet look (Usage, Resources, trace usage, device resources); HUD charts unchanged (ISS-0384). |
| 2026-12-17 | 2.7 | Voice screen (app, both looks) and web chat voice: live captions of both sides under a smaller orb, beyond the Voice/PhoneVoice boards, which showed only the last heard line (user request; ISS-0387). |

## 12. References

`feature-work/ui-redesign/01-audit.md`, `feature-work/ui-redesign/04-design.md` (local notes).


## Change 2026-12-23 (phone shell)

- The quiet phone shell used `extendBody: true` with `SafeArea(bottom: false)`, so the page ran under the translucent tab bar and the last rows / bottom inputs were hidden. It is now `extendBody: false` (the page ends above the bar; the blur no longer shows scrolling content).
- A screen opened from the More page is the shell's body, not a pushed route, so `Navigator.canPop()` was false and it drew no back button. `_withMoreBack` adds a 44 px "‹ More" row above such a screen (key `more-back`). Pushed screens keep their own back buttons. A screen that already draws its own title bar may now show two headers; revisit when those screens get an `embedded` header.

## Change 2026-12-29 (a tab always opens at its own screen, ISS-0464)

- **Cause:** in the quiet look every tab has its own page stack (`PaiTabNavigator`) and nothing ever emptied it, so a
  tab chosen again showed the page left open in it. Tapping the open tab did nothing. On phones a screen opened from
  More is not a pushed route, so the system back button closed the app (Settings included). Not run on a phone or
  emulator (no KVM on the build machine): proven by widget tests with the Android back messages.
- **Change:** `PaiTabNavigator` closes a tab's pages when the tab is left; the shell closes them when the open tab is
  tapped again (`PaiTabStack`, handed down by `PaiTabStackScope`). They are removed without an animation, because a
  hidden tab's tickers are paused. System back on a phone goes from the page to its screen, then More, then Home, and
  only then out of the app; in the HUD look it goes to Home first.
- **Stay open on purpose:** a page that refuses to pop (unsaved skill changes) and a `PaiKeptPageRoute` (the
  terminal opened from a device: closing it would end the shell). A new page that must outlive a tab change uses that route.
- **Known limit:** on phones, opening More, or moving between a tab bar screen and a More screen, still rebuilds every
  tab, so a kept page does not survive that (as before this change).
- **Tests:** `flutter test test/ui/shell_navigation_test.dart` (every tab, tab bar, More, links, system back, desktop).

## Change 2026-12-30 (the app stopped following the selected tab in release builds, ISS-0499 to ISS-0501)

- **ISS-0499, cause:** on the phone (1.4.0-dev.1, release build) every entry opened from More showed the first screen
  opened from there. Every tab is built again when the More page closes, and `PluginsScreen.initState` called
  `onRefreshDevices` (the app's `_refreshDevicesAfterConnect`, which calls the app's `setState` at once) and
  `BuiltinPluginsController.load` (which notifies its listeners at once) in the middle of that build. A release build has
  no assert against `setState` during build: the app element was marked dirty after it had already been rebuilt in that
  frame, the dirty list was cleared without it, and every later `setState` returned early (`if (dirty) return`), so
  `page` changed but the tab switcher built for the first screen stayed. A debug build throws the assert before marking
  anything; the throw became a failed Future that `_refreshDevices` swallowed, so debug builds, the tests and the
  handoff's 26 navigation repros all worked. Found on the phone with a profile build and trace lines (no stack trace
  was ever logged).
- **Change:** `PluginsScreen` makes both calls after its first frame; the app's optimistic `setState` in
  `_refreshDevicesAfterConnect` goes through `_setStateOutsideBuild`, which waits for the frame to end when it is called
  while the tree is being built. Rule for new screens: never call back into the app or notify a shared controller
  from `initState` or `build`; schedule it after the frame.
- **ISS-0500:** the phone's More page started at the top every time it opened (it is built again each time). The shell
  keeps its scroll offset (`_moreOffset`) and the page opens there.
- **ISS-0501:** Devices' "Start a cloud server" only switched to Settings. It now sends a `PaiLinkKind.setting` link
  (`PaiSettingLink.cloudServer`); Settings takes it after the frame and opens the Cloud server section (its page on a
  phone, beside the list on a desktop, the Devices tab in the HUD look).
- **Tests:** `flutter test test/ui/plugins_screen_build_phase_test.dart` (both calls happen outside the build phase),
  `test/ui/shell_navigation_test.dart` ("More opens again where it was scrolled to"),
  `test/ui/quiet_settings_pages_test.dart` ("a link from Devices opens its section", phone and desktop). Each fails
  without its change. Tried on the phone (Redmi Note 9 Pro Max, profile build).

## Change 2026-12-30 (snackbars no longer span the window, ISS-0502)

- **Cause:** both looks' `snackBarTheme` gave a floating snackbar margins only, so it was as wide as the window.
- **Change:** `PaiSnackBarWidth` (`lib/ui/theme/pai_snack_bar.dart`), placed in the signed-in app's and the login screen's `MaterialApp.builder`,
  sets the width for every snackbar: at most 400 px and at most 85 % of the screen, centred. A longer message wraps.
- **Test:** `flutter test test/ui/snack_bar_width_test.dart` (both looks, phone and desktop, with an action and a long message).

# Home and Command Center

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-008 |
| Title | Home and Command Center |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Implementation status | Partially Implemented (T1 to T11 and T13 done; see section 8) |
| Owner | Frontend |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 0.1 |
| Related Documents | [app_architecture.md](app_architecture.md), [feature_screens.md](feature_screens.md), `ui.md` (the product notes), `feature-work/pai-home-command-center/` (audit and task list, local) |
| Related ADRs | none |
| Implementation References | `frontend/lib/ui/shell/pai_tab.dart`, `frontend/lib/ui/devices/device_tile.dart`, `frontend/lib/app.dart` |

## 2. Problem Statement

The app opens on Chat and has seven flat tabs; devices live inside Profile, there is no overview of what is running, and the
web landing page does not say what PAI is. `ui.md` asks for a universal command center: one input that takes any request,
the connected devices, a live view of what a request is doing, and navigation named after what the user does.

## 3. Goals and Non-Goals

Goals: a Home tab whose input uses the existing chat pipeline; a Devices tab with real state; a request timeline built from
the plan history; outcome-grouped capabilities; starter workflows; keep the landing page and the app separate.
Non-goals: a new task, history or scheduler store; a second submit path; mock data; replacing the HUD theme, fonts or icons
(decision D4); changing authorization or confirmation behaviour.

## 4. Current Implementation (audited 2026-12-13)

Already real and reused: streaming chat with per-step progress (`chat/request_progress.dart`), the per-user task feed
(`GET /tasks/events`), plan history and timeline (`GET /plans/{goal_id}/timeline`, not yet used by the app), device list
(`GET /account/devices`), plugin list (`GET /account/plugins`), schedules, watches, agents, personalization. Verified gaps:
`/account/devices` returns only a boolean `connected` although `DeviceStatus` has CONNECTING and ERROR; neither the DAG events
nor the plan timeline say which device ran a step (the app's `Task` model does); resource figures are readable only by admins.

## 5. Proposed Design

- **Tabs:** `PaiTab` (enum, navigation order) is the one place a tab is defined; `PaiApp` keys its screens by it. Labels follow
  the product names where the screen already matches (Assistant, Automations, Settings); the rest are renamed when their screen
  changes (Activity, Capabilities). Home is first, Devices is extracted from Profile.
- **Home:** a hero and one input. It does not talk to the server: it queues the text in `ChatHandoff` and switches to the
  Assistant, whose chat screen sends it through its normal path (planning, streaming, confirmations, attachments, voice).
- **Devices:** the existing `DeviceTile` (now in `ui/devices/`) plus a status from the server (`status` added to
  `/account/devices`, shown only when the server reports it), capabilities, tasks on that device, and, later, resources.
- **Live view:** timeline steps (plans API) joined with tasks (executor, device, error) by id; no percentages, only counts of real states.
- **Capabilities:** a tested table from plugin family to Build / Control / Know / Automate; only registered and enabled plugins.
- **Workflows (D6), in order:** starter gallery (static, filtered by enabled plugins), saved prompts, parameterised workflows
  (the last two get their own design docs).
- **Resources (D5):** an owner-only read route for the latest figures, honouring `allow_resource_reporting`, after the Devices tab.

Coding rules: `AGENTS.md` (widgets only render; services talk to the API; wire values are enums with a tolerant `fromWire`;
new Python is typed, uses Pydantic models and `StrEnum`).

## 6. Design Alternatives

Seven new pages (rejected: duplicates working screens). A new submit endpoint for Home (rejected: chat already plans, streams,
confirms and handles attachments). Joining device data into the DAG events (rejected: a scheduler change for data the task
list already has). A palette and icon-set change (rejected, D4).

## 7. Implementation Plan

T2 extract `DeviceTile`; T3 `PaiTab` and renames; T4 Home; T5 Home sections; T6 Devices tab; T7 resources route; T8 request
timeline; T9 Activity; T10 capability groups; T11 landing copy; T13a starter gallery; T13b saved prompts; T13c parameterised
workflows; T15 web parity. One branch and PR per task.

## 8. Implementation Status

| Task | Status |
|---|---|
| T1 audit of device states, DAG payload, task device ids | Done |
| T2 `DeviceTile` moved to `ui/devices/` (PR #316) | Done |
| T3 `PaiTab` enum, Assistant / Automations / Settings labels | Done |
| T4 Home tab (first tab) with the input, handed to the Assistant through `ChatHandoff`; `ChatScreen` sends it via its own `_send` | Done |
| T5 Home sections: running tasks (live), devices, recent conversations, upcoming schedules, from `HomeOverview`; a conversation opens through `ChatHandoff.openSession` | Done |
| T6a `GET /account/devices` also returns `status` (the backend `DeviceStatus`), PR #331 | Done |
| T6b Devices tab (`ui/devices/devices_screen.dart`): cards with real state, capability count, running tasks, last seen; detail page with capabilities and the device's tasks; `DeviceState` enum (`models/device_state.dart`) with tolerant `fromWire`; Home pills use it. Read-only: management stays in Settings ("Manage") | Done |
| T7 `GET /devices/{id}/resources/latest` (owner-readable summary, PR #333; the app does not draw it yet) | Done (backend) |
| T8a task JSON carries `step_id` and `stage` next to `trace_id` (the request id), PR #334 | Done |
| T8b request steps on the task page (`ui/tasks/request_timeline_view.dart`, `tasks/request_timeline.dart`): `GET /plans/{id}/timeline` joined with the user's tasks by `(stage, step id)` for the device; a step with no known task shows no device; load failure says so with Retry; `PlanStepState` (tolerant `fromWire`) | Done |
| T9 Activity: the Tasks tab is now **Activity** (label and title); its app bar opens **Requests** (`ui/tasks/requests_screen.dart`): `GET /plans` grouped into one row per request (`RequestSummary.fromPlans`: newest plan's status, initial plan's goal), each opening its steps (T8 view). Plugin install/uninstall operations stay on the Plugins screen where the live `plugin.operation` push already shows them (not duplicated) | Done |
| T10 The Plugins tab is now **Capabilities**; "This device" lists plugins under outcome headings **Know / Build / Control / Automate / Other** (`plugins/capability_outcome.dart`, `kPluginOutcomes`: ONE primary outcome per plugin id, unknown ids land in Other and are never hidden). `test/plugins/capability_outcome_test.dart` reads `plugin_registry/plugins` and fails when a registry plugin has no entry. Other devices' plugin lists and the built-in section are not regrouped | Done |
| T11 landing page copy (PR #338) | Done |
| T13a Starter gallery on Home (`home/starter_goals.dart`, `home/plugin_availability.dart`, `ui/home/starter_gallery.dart`): ten curated goals, each with the plugin ids it needs; goals that can run now are listed first and fill the input when tapped (never sent), goals missing a plugin show "Needs X. Turn it on in Capabilities." and open that tab. Availability = built-in plugin switched on, or a device plugin enabled on this or another device. Web (`chat.html`) parity is T15 | Done (app) |
| T13b Saved prompts: backend `/saved-prompts` (PAI-API-007, PR #340); app: a bookmark next to Home's send button saves the typed request, a "Saved prompts" list under the input fills it again (never sends it) and notes the use, trash deletes (`home/saved_prompts_controller.dart`, `ui/home/saved_prompts_section.dart`). Approvals are decided when the request is sent. Scheduling a saved prompt is not added (Automations already schedules a goal) | Done |
| T13c Parameterised prompts (PAI-FE-009): a saved prompt may hold `{blanks}`; using it asks for each (`home/prompt_template.dart`, `ui/home/prompt_parameters_dialog.dart`) and puts the finished request into the input, never sent. App only, the server never interprets blanks | Done |
| T14, T15 | Not started |

## 9. Testing and Validation

`test/ui/pai_tab_test.dart` (order, debug-only tab last, reminders index, labels, destinations), `test/ui/home_screen_test.dart` (text, trimmed send, keyboard send, blank, examples fill but do not send, small and large windows), `test/chat/chat_handoff_test.dart`, `test/chat/chat_handoff_chat_screen_test.dart`, `test/home/home_overview_test.dart` (active tasks only and newest first, recent conversations, enabled schedules soonest first, one failing source does not blank the others, live updates and resync), `test/ui/home_sections_test.dart` (real device names and states, empty and failed sections, taps) (a Home request is sent through `_send`; a draft or attached files are never mixed in, the request goes to the composer instead; a request waits while a reply is written). Full local run through
`scripts/run_tests_parallel.py`: see the PR. Goldens are skipped in CI and differ locally by SDK; none were changed.

## 10. Known Limitations and Future Work

Home sections list only what the services return; a device pill shows the real state (online, offline, connecting, error; unknown counts as offline). Home (T4) takes text only: attachments and voice are used on the Assistant tab it hands over to. The app now opens on Home, not on Chat.

Goldens were not regenerated (the shell tests build their own destination lists, so no committed image shows a renamed label).
The landing page was rewritten in T11; the web chat page gets the starter goals, saved prompts and blanks in T15 (PR #343), with device-plugin goals left to the app because the web page cannot tell what a device has. ISS-0282 (2026-12-22) fixed that: `GET /account/device-plugins` lists the plugin ids installed and enabled on the caller's online devices and the page shows those goals too (`PAIPromptTools.split(goals, isOn, deviceHas)`; if the call fails they stay hidden).

**Phone navigation (follow-up to T3, 2026-12-14).** Nine tabs in a phone's bottom bar were cluttered (a Material bar holds 3 to 5). `PaiTab.phonePrimary` marks the daily tabs (Home, Assistant, Activity, Devices); `PaiShell` shows those plus a **More** item whose sheet lists the rest (Agents, Notes, Capabilities, Automations, Settings), reports the tab's real index (so `PaiApp` is unchanged) and keeps More highlighted while a tab from it is open. Wide screens keep the full rail. Tests: `test/ui/more_menu_test.dart`. Decision D2 also wanted Agents INSIDE Automations; that fold is not built (Agents is its own entry in More; ISS-0288).

**Reconciliation (T14).** Tasks T1 to T11, T13a, T13b, T13c and T15 are built; T12 was dropped by decision (D4, keep the existing theme); T14 is this record. Total 16 = 15 built + 1 dropped, none blocked. Reused as they were: `HudPanel`, `StatusChip`, `DeviceTile`, `ChatService`, the task SSE feed, `GET /plans/{id}/timeline`, `/account/plugins`, the schedule service. Extended: `Task` (request/step/stage), `DeviceInfo` (state), `GET /account/devices` (status), the task JSON (`step_id`, `stage`), `PaiTab`, the Plugins screen (outcome groups), `chat.html`, `home.html`. New: `HomeOverview`, `ChatHandoff`, `DeviceState`, `RequestTimeline`, `PluginAvailability`, the starter goals, `/saved-prompts`, `PromptTemplate`, `GET /devices/{id}/resources/latest`. What is left is in ISSUES (ISS-0279 to ISS-0283).

**Device capabilities (bugfix, 2026-12-14).** The Devices tab showed no capabilities: it read the device record's own list (`DeviceInfo.capabilities`, the server's `DeviceCapability` with a `name` field, usually empty) and parsed it as `id`, so titles were blank. What a device can do comes from the plugins installed on it. The detail page now loads them (`PluginManager.capabilitiesOnDevice`: `GET /plugins/device/{id}/installed` for another device, the local registry for this one, capability ids from the catalog or the installed version), lists each plugin with its ids, marks a disabled plugin OFF, and says when nothing is installed (with Retry on a failed read). The card no longer shows a count taken from the empty record. Caveat: ids come from the catalog's NEWEST version when the device is another one, so a device on an older plugin version may list a capability it does not have yet. Tests: `test/plugins/device_capabilities_test.dart`, `test/ui/devices_screen_test.dart`.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-14 | 1.1 | Phone bottom bar: four tabs plus a More sheet |
| 2026-12-13 | 1.0 | T13c: saved prompts with fill-in blanks |
| 2026-12-13 | 0.9 | T13b: saved prompts (app) |
| 2026-12-13 | 0.8 | T11 landing copy, T13a starter gallery |
| 2026-12-13 | 0.7 | T10: Capabilities, grouped by outcome |
| 2026-12-13 | 0.6 | T9: Activity (Tasks renamed) with a Requests list |
| 2026-12-13 | 0.5 | T7, T8: resources summary route, `step_id`/`stage` on tasks, request steps on the task page |
| 2026-12-13 | 0.4 | T6: Devices tab, `DeviceState`, `status` on `/account/devices` |
| 2026-12-13 | 0.3 | T5: Home sections; `PendingPrompt` renamed `ChatHandoff` (also opens a conversation) |
| 2026-12-13 | 0.2 | T4: Home tab and the hand-off to the Assistant |
| 2026-12-13 | 0.1 | Created with T1 to T3 |

## 12. References

`ui.md`; PAI-FE-001, PAI-FE-004; `docs/developer_guides/coding_standards.md`.

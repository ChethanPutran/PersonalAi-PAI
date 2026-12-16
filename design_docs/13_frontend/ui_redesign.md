# UI Redesign: Two Looks (Quiet and HUD)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-011 |
| Title | UI Redesign: Two Looks (Quiet and HUD) |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Implementation status | Partially Implemented (phases 1 and 2: look setting, theme, shared widgets, components, shell, Home, Assistant; see section 8) |
| Owner | Frontend |
| Created / Updated | 2026-12-16 / 2026-12-16 |
| Version | 0.1 |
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
  one-line composer. The HUD chat is unchanged.
- Checked against the boards side by side (`test/ui/quiet_mockup_test.dart` renders Home and Assistant with the
  mockups' sample data at both sizes, light and dark; goldens `test/goldens/quiet_*`).

Differences from the boards that are deliberate (the data or feature does not exist yet): no "Any device" chip (a
request cannot target a device), no notifications bell, no step progress bar or step count on Home (tasks carry none),
plan steps are named by capability (`Running shell.exec`: the stream sends no step title), the approval still opens the
approval dialog instead of the inline card (inline approval comes with the Activity phase), no Stop button while a
reply streams (the chat API has no cancel), session rows show "N messages · time" (no last-message preview), and the
account avatar shows initials from the sign-in e-mail (there is no display name yet).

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

## 9. Testing and Validation

- Backend: `.venv/bin/python -m pytest tests/server/test_appearance_api.py tests/admin/test_reload.py tests/admin/test_theme_tokens.py -q`
  (setting, default, unknown value, public endpoint, page stamping, live reload, web/app colour parity).
- Mockup match: `flutter test test/ui/quiet_mockup_test.dart test/ui/quiet_shell_test.dart` (Home and Assistant at
  1280 x 800 and 390 x 844, light and dark, against goldens; sidebar groups, search, account menu, badge, tablet rail,
  phone tab bar and More page).
- App: `flutter test test/appearance test/ui/looks_test.dart` (parsing, service restore/refresh/offline, theme per look,
  contrast, every main screen built in both looks, dark and light, with no exception; the shell in both looks at phone,
  tablet and desktop sizes with every destination reachable).

## 10. Known Limitations and Future Work

- The app picks up a changed look on its next start, resume or server change, not instantly.
- Screens still contain HUD-specific inline styles until their phase.
- The committed goldens predate this Flutter version (they fail on `main` too; 17 of them in `screens_golden_test` and
  `tasks_goldens_test`, re-checked 2026-12-16 on an unmodified `main`); regenerate them for both looks in phase 5.
- The test renderer draws blurred shadows as flat bands, so the quiet goldens show a hard edge under raised cards that
  the running app does not.
- Phones get an inline approval card, the step titles and a reply Stop button only when the backend provides them.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-16 | 0.1 | Audit, direction, phase 1 (look setting and theme infrastructure). |
| 2026-12-16 | 0.2 | Phase 2: components, motion primitives, shell, Home, Assistant; rail overflow fixed (ISS-0362). |
| 2026-12-16 | 0.3 | Phase 2b: mockup-matched tokens, icons, building blocks, navigation, Home and Assistant. |

## 12. References

`feature-work/ui-redesign/01-audit.md`, `feature-work/ui-redesign/04-design.md` (local notes).

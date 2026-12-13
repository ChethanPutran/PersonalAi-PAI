# frontend/ — Flutter app (Android + Linux desktop)

Adds to the root `AGENTS.md`; Dart rules are in `docs/developer_guides/coding_standards.md#dart-flutter`.

- Lints: `flutter_lints`. Before you finish: `cd frontend && flutter analyze --no-fatal-infos && flutter test`.
  Do not add new warnings; the info-level backlog is known (`deprecated_member_use`).
- Layers: `lib/services/` talks to the API and holds state, `lib/models/` holds typed models, `lib/ui/` only renders.
  No HTTP calls, JSON parsing or business rules in widgets.
- Wire values (statuses, event and frame types) are Dart `enum`s with an explicit `wire` value and a tolerant `fromWire`
  (unknown value -> an `unknown` member, never a crash). Do not compare raw strings in the UI.
- No `dynamic`, no unchecked `as` casts on JSON outside `fromJson`. Public classes get `///` docs.
- Never put secrets or the user's password in code, logs or tests. The login token is stored through the existing secure
  storage service only.
- UI changes that alter a golden: regenerate on purpose (`flutter test test/ui --update-goldens --plain-name "<name>"`) and
  look at the image. `test/ui/failures/` is committed; leave it. The HUD backdrop animates forever: use fixed `pump`s.
- Android native code lives in `android/` (Kotlin + JNI plugin bridge): keep the ABI stable.

# Frontend Testing and Goldens

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-005 |
| Title | Frontend testing and golden images |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (suite exists; 2 golden tests fail locally; full suite not run) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [app_architecture.md](app_architecture.md) |
| Related ADRs | none yet |
| Implementation References | `frontend/test/`, `frontend/test/flutter_test_config.dart`, `frontend/test/ui/golden_harness.dart`, `frontend/test/ui/fakes.dart`, `frontend/test/goldens/` |

## 2. Current Implementation

- 91 `*_test.dart` files in 24 folders mirroring `lib/` (counts in [feature_screens.md](feature_screens.md)); 56 PNG files (goldens in `test/goldens`, failure images in `test/ui/failures/`, committed on purpose per CLAUDE.md).
- Test doubles: abstract API per feature plus fakes (`test/ui/fakes.dart`, `test/cloud_server/fake_cloud_api.dart`); `SseClient`, `delay`, `now` and `Random` are injectable so reconnect/backoff tests run without real time.
- `test/flutter_test_config.dart`: when `PAI_SKIP_GOLDENS=1` the golden comparator always passes (layout and exceptions still fail); CI sets it until goldens are regenerated for CI's Flutter version, because text rendering differs by a few pixels between versions.
- Kotlin/Android has no tests; the only native test is `linux/runner/agent/permissions/permission_manager_test.cc`.

## 3. Run results (2026-12-11, local, Flutter at `~/Desktop/flutter_sdk`)

| Command | Result |
|---|---|
| `flutter test test/tasks test/terminal test/notes test/cloud_server test/plugins test/device` | 206 passed, 2 failed (`tasks_goldens_test.dart`: "live states..." and "retrying card..."). The retrying card failure is a pixel diff of 0.31% (469 px) against `test/goldens/tasks_retrying.png`. |
| `flutter analyze` | 129 issues, 0 errors, 0 warnings, all `info`, 122 of them `deprecated_member_use` (e.g. `package:flutter/material.dart` deprecated in favour of `material_ui`, `test/watch/watches_screen_test.dart:1`). |

The test run left an untracked `test/tasks/failures/` folder, which was deleted afterwards. The full suite (`flutter test`, claimed about 770 tests) was not run.

## 4. CLAUDE.md claim check

- "`flutter analyze` (clean)": **contradicted** in the present tree: 129 info-level findings (no errors or warnings).
- "Goldens regenerated on purpose": consistent; the 2 failures look like version drift of the local Flutter against committed images (the harness comment says as much); not verified by regenerating.
- "about 770 tests": not verified (91 files).

## 5. Known limitations

- Golden comparison is skipped in CI, so golden regressions are only caught locally.
- No integration or device-level tests (emulator) were found.

## 6. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited document | Audit pass |

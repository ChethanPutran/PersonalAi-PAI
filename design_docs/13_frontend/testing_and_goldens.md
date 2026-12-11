# Frontend Testing and Goldens

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-005 |
| Title | Frontend testing and golden images |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (full suite RUN 2026-12-11: 1108 passed, 28 failed, all 28 golden pixel diffs) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.1 |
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

The test run left an untracked `test/tasks/failures/` folder, which was deleted afterwards. The full suite was run in the deep audit (3.1).

### 3.1 Deep audit 2026-12-11: full `flutter test`

Command: `cd frontend && flutter test --no-pub` (Flutter 3.50.2, ~2 min 22 s, one process).

| Result | Value |
|---|---|
| Passed / failed | **1108 / 28** (1136 tests; CLAUDE.md's "about 770" is stale) |
| Kind of failure | all 28 are golden pixel diffs of 0.00% to ~0.2% (one at 66 px, one at 1 px); no logic, layout or exception failure. Files: `test/chat/markdown_golden_test.dart` (4), `test/permissions/confirmation_dialog_test.dart` (2) and `permissions_screen_test.dart` (1), `test/schedules/schedules_golden_test.dart` (4), `test/tasks/tasks_goldens_test.dart` (2), `test/ui/screens_golden_test.dart` (15) |
| `flutter analyze --no-pub` | 129 info, 0 errors/warnings (unchanged) |
| Side effects | the run rewrote tracked failure PNGs under `test/*/failures/` and created untracked ones; restored with `git checkout -- test` and `git clean -fdq test`, `git status` clean afterwards |

The earlier "2 failures" was a six-folder subset; the whole tree has 28, i.e. the committed goldens match none of this machine's text rendering, and CI hides them with `PAI_SKIP_GOLDENS=1`. With the variable set these tests only render (layout/exception failures would still show). Not re-run with the variable.

### 3.2 Feature folder to test folder map

Folders with tests: agents 2, channels 3, chat 13, cloud_server 1, config 2, core 1, device 2, documents 8, notes 1, overlay 1, plugins 11 (+ `permissions` 6, `plugin_settings` 2, `ui` 12), profile 2, schedules 3, tasks 6, terminal 1, transfer 4, updates 5 (+ `vectors.json`), voice 4, watch 1. Without their own tests: `auth` (only imported by two tests), `notifications`, `protocol`, `models` (covered indirectly by 23 files), `help` (one top-level test), Kotlin/JNI (none), Linux C++ (`permission_manager_test.cc`, not built).


## 4. CLAUDE.md claim check

- "`flutter analyze` (clean)": **contradicted** in the present tree: 129 info-level findings (no errors or warnings).
- "Goldens regenerated on purpose": consistent; the 2 failures look like version drift of the local Flutter against committed images (the harness comment says as much); not verified by regenerating.
- "about 770 tests": **stale**: 1136 tests run (91 files).
- "Everything passes in ONE process": **contradicted locally** for the goldens (28 pixel failures); CI skips them.

## 5. Known limitations

- Golden comparison is skipped in CI, so golden regressions are only caught locally.
- No integration or device-level tests (emulator) were found.

## 6. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited document | Audit pass |
| 2026-12-11 | 1.1 | Full suite run, folder map | Deep audit |

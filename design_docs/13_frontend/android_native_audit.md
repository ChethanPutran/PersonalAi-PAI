# Android Native and Linux Runner Audit

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-006 |
| Title | Android Native and Linux Runner Audit |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (read line by line; never built or run on a device or emulator) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [device_plugin_runtime.md](device_plugin_runtime.md), [client_security_review.md](client_security_review.md), [updates README](../../frontend/lib/updates/README.md) |
| Related ADRs | none yet |
| Implementation References | see the evidence column of each table |

Evidence labels: **confirmed** = read at file:line or ran it; **unverified** = reasoned from code, not run on a device.

## 2. Scope

`frontend/android/app/src/main` (Kotlin 1865 lines, `cpp/native_loader.cpp` 219 lines, `AndroidManifest.xml`, `res/xml`), `frontend/android/app/build.gradle.kts`, `frontend/linux/runner/agent/` (C++). Not built: no Android SDK/NDK run, no emulator. Everything below is from reading code unless it says otherwise.

## 3. AndroidManifest.xml (confirmed by reading `AndroidManifest.xml`)

| Item | Finding |
|---|---|
| Exported components | `MainActivity` (launcher, required). `PaiAccessibilityService` is `exported=true` but guarded by `BIND_ACCESSIBILITY_SERVICE` (only the system can bind): normal. `PaiOverlaySettingsActivity` is `exported=true` with no permission and no intent filter: any installed app can start it by explicit component name and flip the floating-button switch (`OverlayHub.setEnabled`). The system settings gear needs it exported, so this is accepted; impact is only showing/hiding the overlay (Low). No receivers, no content providers, no custom-scheme or `https` intent filters (no deep links). |
| Cleartext / network security config | No `networkSecurityConfig`, no `usesCleartextTraffic`. Android blocks cleartext for the Java HTTP stack by default for target SDK 28+, but the app uses `dart:io` sockets through `dio`/`web_socket_channel`, which do not consult Android's network security config (inference, unverified on device): so `http://` and `ws://` server addresses entered in Profile > PAI server work and carry the JWT in clear. The default Android base URL is `http://10.0.2.2:8000` (`lib/config/app_config.dart`). No certificate pinning anywhere (grep for `badCertificate`, `SecurityContext`, `HttpOverrides` in `lib/`: only update_download.dart classifies TLS errors). |
| Backup | No `android:allowBackup`, no `fullBackupContent`, no `dataExtractionRules`: Auto Backup is ON by default. The login JWT (7-day) lives in `FlutterSharedPreferences` (`lib/auth/auth_service.dart:24-26,74-102`), so it is eligible for cloud/adb backup (consequence inferred, unverified). |
| Permissions | CAMERA, READ_EXTERNAL_STORAGE, READ_MEDIA_IMAGES, MANAGE_EXTERNAL_STORAGE (All files access, user must switch it on in Settings), POST_NOTIFICATIONS, FINE/COARSE/BACKGROUND location, RECORD_AUDIO, READ_CONTACTS, MODIFY_AUDIO_SETTINGS, BLUETOOTH (legacy only: `BLUETOOTH_CONNECT/SCAN` are mapped in `PermissionManager` but not declared, so Android 12+ bluetooth requests cannot be granted: bug, Low), INTERNET, ACCESS_NETWORK_STATE, REQUEST_INSTALL_PACKAGES. Broad but each is tied to a plugin; `queries` limited to launcher/VIEW https/speech. |
| Release signing | `build.gradle.kts:90-93`: release falls back to the DEBUG signing config when `android/key.properties` is absent (CI writes it). A local release build is therefore debug-signed and cannot update an installed release build. `applicationId = com.example.pai_mobile`. |
| Firebase | `google-services.json` is gitignored (`frontend/.gitignore:20`), `firebase-analytics` is a dependency (analytics collection not disabled in the manifest). `PushService` logs the FCM token with `debugPrint` (see PAI-FE-007). |

## 4. Accessibility service and overlay (confirmed by reading `agent/accessibility/*`, `res/xml/pai_accessibility_service.xml`)

- Event types: `typeWindowStateChanged` only (no typing/keystroke events): matches the manifest comment. Capabilities: `canRetrieveWindowContent`, `canPerformGestures`, `canTakeScreenshot` (API 30+), flags `flagRetrieveInteractiveWindows|flagIncludeNotImportantViews|flagReportViewIds`. The service does nothing until the user enables it in Android Settings.
- `PaiAccessibilityService.dispatchGesture` refuses any stroke whose point lies on the floating button or open panel (`PaiOverlay.coversPoint`, 8 dp slop), so an agent cannot tap Approve for itself. This guard covers gestures only; `PaiHost.accessibility.activeRoot()` hands the live node tree to the plugin, so a plugin that performs `ACTION_CLICK` on nodes does not pass through it. The overlay windows are `TYPE_ACCESSIBILITY_OVERLAY` (normally not part of `rootInActiveWindow`), so this is probably not reachable (unverified).
- `PaiOverlay` does not set `filterTouchesWhenObscured`; another app drawing over the panel could in principle cover Allow/Deny (tapjacking). Low, unverified.
- The panel never holds credentials: `OverlayHub.send` forwards taps to Flutter (`lib/overlay/overlay_controller.dart`), which re-fetches paused tasks and acts only if the task is still awaiting confirmation, and `decisionFor` offers only scopes the server allowed, else once. Panel text shows `title` plus the first THREE parameters (`summarize`: `parametersSummary.take(3)`), each already cut to 120 characters by the server. Approvals via the panel use `defaultBinding` (for `computer.*` the server default is ANY parameters), so a session approval from the panel is broader than the user can see there. Medium (approvals, see PAI-FE-007).
- `OverlayHub.isEnabled` defaults to TRUE: the overlay appears as soon as the user turns on the accessibility service.

## 5. Plugin host and JNI bridge (confirmed by reading `PluginChannel.kt`, `CAbiPluginModule.kt`, `native_loader.cpp`)

| Finding | Severity | Evidence |
|---|---|---|
| `loadNativeModule` replies with `Dispatchers.Main.run { result.success(out) }`: `run` is Kotlin's `T.run` extension, so the lambda runs on the IO thread that launched it; it is NOT a switch to the main thread (`withContext(Dispatchers.Main)` would be). Flutter requires `MethodChannel.Result` replies on the platform thread; in debug builds this can throw, in release it is a race. Unverified at runtime. | Medium bug | `PluginChannel.kt` (loadNativeModule branch) |
| Use-after-free race: `CAbiPluginModule.destroy()` is `@Synchronized` and calls `nativeDestroyModule` (which `delete`s the `LoadedModule`), but `invoke` only checks the `destroyed` flag unsynchronised before `nativeInvoke(handle...)`; `unloadNativeModule` or a rollback can run while a capability call is in flight on another coroutine, and the JNI code dereferences `loaded->mod` without a guard. Unverified (needs a plugin and a stress test). | Medium bug | `CAbiPluginModule.kt:30-47,36-40`; `native_loader.cpp` `nativeInvoke` |
| `call.argument<String>("x")!!` on `artifactPath`, `nativeModule`, `capability`: a missing argument throws a Kotlin NPE inside the handler (app crash, not a channel error). Only Dart calls it, so Low. | Low | `PluginChannel.kt` |
| JNI marshalling is string-only: `params.values` are `toString()`-ed (nested maps/lists become Kotlin `toString`, not JSON) and results come back as strings, with `ok` the string `"false"`/`"true"` (the Linux channel converts `ok`; Android relies on the plugin/Dart to). Type loss, not a vulnerability. | Low mismatch | `CAbiPluginModule.kt:40-46`; `native_loader.cpp`; `linux/.../plugin_channel.cc` `ToFlMap` |
| `dlopen(path, RTLD_NOW|RTLD_LOCAL)` of a downloaded `.so` and `DexClassLoader` of a downloaded dex run IN the app process with the app's permissions. Integrity = SHA-256 from the catalog served by the same backend; there is NO signature check on plugin artifacts (the self-update path has one). The dex is made read-only first (Android 14). A compromised backend or catalog can therefore push native code to every device that installs/updates a plugin (the user still has to install and enable it, and a fresh version is disabled until enabled). Documented trust model, but High-impact by design. | Medium design | `lib/plugins/plugin_installer.dart:241-312`; `KotlinPluginLoader.kt`; `native_loader.cpp:30-60` |
| ABI check is only `abi_version == 1` after `create()` has already run plugin code. | Low | `native_loader.cpp:52-58` |
| `PermissionManager.logicalToOs` omits `screen`, `input`, `clipboard`, `network`; those logical names map to no OS permission and are therefore reported granted by `request()`/`missing()` (empty list = nothing missing). Screen/input are guarded by the accessibility service instead, but the per-plugin "pending/denied" model of the Linux runner does not exist on Android. | Low gap | `PermissionManager.kt:26-60,75-100` |
| `PermissionManager.request` stores one `pendingCallback`; two overlapping `request` calls (two plugins installing) overwrite it and the first never completes. | Low bug | `PermissionManager.kt:106-112,164-175` |

## 6. UpdateInstaller (confirmed by reading `update/UpdateInstaller.kt`)

Strong: package name must match, signed versionCode must equal the APK's and be newer, signer set must equal the installed one or be reachable through the signing-lineage, bytes are re-hashed while copied into a `PackageInstaller` session pinned to the app's package, size and hash compared before `commit`, status receiver is `RECEIVER_NOT_EXPORTED` on 33+ with an explicit package. No findings except: on API < 33 `registerReceiver(r, filter)` registers an exported receiver for an action that is only consumed through a `PendingIntent` bound to this package (the sender check is the `sid != activeSessionId` guard; another app could send a forged broadcast for the current session id and fake a `success`/`failure` status to Dart: Low, unverified). The Dart side verifies the Ed25519 signed manifest first (see the Dart crypto notes in PAI-FE-007); the shared trust model of `device/src/pai_update/README.md` matches (https, signed sha256 and size, fail closed with no key).

## 7. Linux runner C++ (confirmed by reading `linux/runner/agent/**`)

- `permission_manager.cc`: per-plugin decisions in `$XDG_CONFIG_HOME/pai/permissions.json` (dirs 0700; the file itself is written with default umask), nothing auto-granted (`kAutoGranted` empty), consent-required set includes screen/camera/microphone/clipboard/filesystem/network/accessibility/input/shell/exec; `pai.computer_control` has its own env gates (`PAI_CC_INPUT_CONSENT`, `PAI_CC_SCREEN_CONSENT`); revoke unsets the env var immediately. `Serialize` does not escape `"`/`\` in keys; plugin ids are constrained by the manifest pattern `^[a-z][a-z0-9._-]*$` so the injection is latent only. Legacy shared decisions are dropped on load. Native test `permission_manager_test.cc` exists but was not built here.
- `dynamic_loader.cc`: same `dlopen`+ABI check as Android with RAII cleanup (`shared_ptr<Handle>`), so unload cannot free a module still in use by a call that holds the pointer (better than Android).
- `native_module_registry.cc`: registers under the caller's key and only warns when it differs from the module's own name (a plugin could register under another plugin's id? `Register` refuses only when the self-reported name is already registered). Low.

## 8. Tests

No Kotlin or JNI tests exist (`find frontend/android -name '*Test*'` finds none). The only native test is `permission_manager_test.cc`.

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First version | Deep audit |
| 2026-12-12 | 1.1 | Android build moved to Gradle 9.3.1 / AGP 9.1.1 and `compileSdk` 37 (`build.gradle.kts` forces every plugin library to 37 in `afterEvaluate`, because `flutter_pcm_sound` pins 33 and its androidx dependencies need 34+); Gradle heap 3 GB, Kotlin daemon 1 GB (see ISS-0228). Verified by `flutter build apk --debug` only; not launched on a device in this change | Flutter 3.50 refuses Gradle < 9.3.1 and AGP < 9.1.1 |
| 2026-12-23 | 1.2 | Linux runner: the window shows the PAI icon and the title "PAI". `runner/my_application.cc` loads `data/pai.svg` (next to the executable, found through `/proc/self/exe`) as the window icon and draws it in the GNOME header bar (which does not draw window icons); `CMakeLists.txt` installs `runner/pai.svg` (a copy of `device/src/pai_update/pai.svg`) into the bundle. Built with `flutter build linux --release`; the icon was not yet seen on a screen. The menu entry must be named after `APPLICATION_ID` (`com.example.pai_mobile.desktop`) for GNOME on Wayland to match the window to it | The title bar showed no icon and the name `pai_mobile` (ISS-0414) |

# Computer Control Plugin (computer_control_linux, computer_control_android)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-012 |
| Title | Observe and act on a device UI: the shared capability contract |
| Module | [02 Plugin system](README.md) |
| Status | Approved (contract in `src/pai/agent/COMPUTER_CONTROL.md`; this document records the plugin side) |
| Implementation status | Implemented (manifests Verified; native/Kotlin behaviour and its in-tree tests were not run) |
| Created / Updated | 2026-12-11 / 2026-12-15 |
| Version | 1.2 |
| Related | [plugin_catalogue.md](plugin_catalogue.md), [manifest_and_schema.md](manifest_and_schema.md); agents module (11) owns the ReAct loop and `pai.agent.computer` |
| Implementation references | `plugin_registry/plugins/computer_control/1.0.2/linux/` (`manifest.json`, `src/cc_atspi.cpp`, `cc_x11.cpp`, `cc_input.cpp`, `cc_model.cpp`, `computer_control_plugin.cpp`, `tests/`), `.../1.0.2/android/` (Kotlin `plugin.dex`), `src/pai/agent/COMPUTER_CONTROL.md`, `plugin_registry/shared/` (portal, screen capture, input keys) |

## 2. Problem

An agent must see what is on a screen and act on it the same way on a Linux desktop and an Android phone, without the plugins
containing any planning logic.

## 3. Current implementation

- Two manifest ids, one folder (`computer_control`): `computer_control_linux` (native C++, desktop, x86_64) and `computer_control_android` (Kotlin, phone/tablet, x86_64 + arm64); three versions each (1.0.0 to 1.0.2). Linux builds on the existing `input`, `screen` and `desktop` plugin code (same remote-desktop portal session, capture path and permission prompts) and adds the AT-SPI accessibility tree and element addressing; Android uses the accessibility service.
- Same 11 capabilities on both: `computer.status` (low, no prompt, reports `ready`, `missing`, `how_to_fix`), `computer.observe` (medium, `screen`, asks first), `computer.click|long_press|type|key|scroll|swipe` (high, `input`, ask first), `computer.apps.list` and `computer.apps.foreground` (low), `computer.apps.launch` (medium, asks first, no permission declared; the platform's own consent applies). Top-level permissions `screen`, `input`; every capability declares `outputSchema`. The Linux manifest states risks explicitly; the Android manifest leaves them to inference for the unprompted ones (inferred low).
- The plugins are small, stateless actions; observation (compact element list, stable ids within one `observation_id`), planning and verification live in the backend agent (`pai.agent.computer.format_observation`, prompt `prompts/agent/react` v1.1.0). Native plugins return flat string maps, so structured fields arrive as JSON strings that the backend decodes.
- Safety layering: manifest confirmation on every acting capability, the `input` permission rule (once per action by default; `security.authorization.input_grant_scope: session` can offer a session grant), and the device-side OS prompt (portal dialog, Accessibility Service). `agent.*` and `chat.*` cannot be agent tools; agent calls go through `orchestrator.execute_action`.

## 4. Implementation status

Implemented. Manifests Verified (`pai-validate-manifests`, schema parity, permission resolution, 2026-12-11). The Linux plugin carries four test layers in `plugin_registry/plugins/computer_control/1.0.x/linux/tests` (C++ unit binary under ASan/UBSan, C-ABI/consent/validation tests, mock portal on a private D-Bus, end-to-end against a private X server with an accessible GTK app); the Android Kotlin `ControlRulesTest` exists. None of these were run for this document, and no test in `tests/` exercises the plugin. Linux 1.0.6 (2026-12-15): the four layers moved to `plugin_registry/tests/plugins/computer_control_linux/test_computer_control_linux_native_behaviour.py` (a version folder may no longer carry test files, ISS-0347; the C++ unit test, the e2e driver, session script and GTK fixture stay in `1.0.6/linux/tests/`) and were run against the rebuilt library with the output-schema tests: 91 passed, including the end-to-end run on a private Xvfb + AT-SPI desktop; not on a real user desktop session.

## 5. Known limitations

- Observation results (UI tree and optional screenshot: base64 on Android, a blob descriptor on Linux 1.0.4 and later) are not declared `sensitiveResult` in the manifests and `computer.observe` is not in the built-in masking defaults of `observability/sensitive.py` (`computer.type` `text` is). Whether traces store the observation needs verification.
- The contract cites a spec at `.idea/components/computer_control.md`; that file exists in the working tree but `.idea/*` is gitignored, so the spec is not part of the repository and is not a stable reference.
- All three versions share one binary (`libpai_computer_control.so` and `plugin.dex` have identical sha256 across 1.0.0 to 1.0.2), so the patch bumps carry no code change visible in the artifacts.
- `computer.apps.launch` declares no permission; on Android the manifest relies on inference.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
| 2026-12-15 | 1.1 | `plugin_registry/contracts/computer.json` is the machine-checked form of `COMPUTER_CONTROL.md`. `computer_control` 1.0.5: Android (`plugin.dex` rebuilt) returns and declares `keys`, `method`, `amount`, `typed`, `count`, `error` / `message`, `how_to_fix` (old `key`, `via`, `steps`, `typed_length`, `field_length` still returned, undeclared, for one version) and accepts `observation_id` on long_press / scroll / type; Linux is a manifest-only bump (descriptions; library unchanged): `computer.long_press` `method` still missing (the build needs libatspi2.0-dev and libxtst-dev, not installed on the build host). Android's screenshot shape (`mime`, `base64`) differs from Linux's (`image` blob) as documented, so Android leaves `screenshot` undeclared | PAI-ORCH-034 7.6, ISS-0339 |
| 2026-12-15 | 1.2 | `computer_control` 1.0.6 (Linux): `computer.long_press` returns `method` (`pointer`, the word `computer.click` uses for pointer events; Linux has no long-click accessibility action, so a press is always pointer press, hold, release); library rebuilt once libatspi2.0-dev and libxtst-dev were installed. The in-folder end-to-end driver (`tests/e2e_driver.py`) still expected the text-only results of the C ABI v1 and failed on 1.0.5; 1.0.6's reads the typed results and the screenshot blob and checks long_press's `method`; the pytest file that drives it moved to `plugin_registry/tests/plugins/computer_control_linux/`. The shared-contract known-gaps list is now empty | PAI-ORCH-034 7.6, ISS-0339 |

# Browser Plugin (browser_linux)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-011 |
| Title | Playwright-backed web automation on a server device |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built); defects below need fixing |
| Implementation status | Partially Implemented (`browser.navigate` works and its HTTP-error mapping is tested; `fillForm` and `book` are mismatched with their manifest) |
| Created / Updated | 2026-12-11 / 2026-12-15 |
| Version | 1.1 |
| Related | [plugin_catalogue.md](plugin_catalogue.md), [manifest_and_schema.md](manifest_and_schema.md) (no manifest/code parity test), [plugin_lifecycle.md](plugin_lifecycle.md) (dependency install) |
| Implementation references | `plugin_registry/plugins/browser/1.0.6/linux/manifest.json`, `.../linux/artifact/browser_plugin.py` (260 lines: `BrowserPlugin`, `http_failure`, `create_plugin`), `device/src/pai_device/plugins.py` (`PythonPluginAdapter`, dependency install), `plugin_registry/tests/plugins/browser_linux/test_browser_navigate_http_errors.py`, `.../test_browser_manifest_conformance.py`; newest version `plugin_registry/plugins/browser/1.0.9/linux/` |

## 2. Problem

Open a page, read its text, fill and submit a form, or run a short booking flow, from a server device, with the user confirming
every action.

## 3. Current implementation

- Manifest `browser_linux` 1.0.6 (folder `browser`, six versions 1.0.1 to 1.0.6, `schemaVersion` 2), `type: python`, `runtime.kind: server`, `deviceTypes: [server]`, x86_64, `platforms.linux.entrypoint: create_plugin`. `dependencies`: `playwright>=1.48,<2.0`, `httpx>=0.27,<1.0`; `postInstall: python -m playwright install chromium` (run by the device agent when the plugin is installed; Chromium's system libraries must be in the device image, see CLAUDE.md "Plugin dependencies"). No `permissions` at any level.
- Capabilities (all `requireConfirmation: true` with a generic reason; no explicit `risk`, so inferred MEDIUM; all declare `outputSchema`): `browser.navigate {url, wait_until}`, `browser.fill_form {url, fields, submit_selector, screenshot}`, `browser.book {start_url, steps[]}` (snake_case since 1.0.8; the code still accepts `browser.fillForm`, `waitUntil`, `submitSelector`, `startUrl`). Since 1.0.9 (artifact byte-identical to 1.0.8) every capability and parameter is described for the planner, `fill_form.fields` is documented as a map of CSS selector -> text (`additionalProperties: {type: string}`, which `pai-validate-manifests` now accepts as a declared shape), and the result descriptions follow the code: `screenshot`, `fill_errors`, `submit` and `screenshots` are null when unused, navigate failures carry `error`, `message`, `hint`, `retryable` (ISS-0346). The code also reads an undeclared `user_id` (cookie jar per user), left undeclared on purpose (see section 5).
- Code: one lazily started headless Chromium (`--no-sandbox --disable-dev-shm-usage`), a lock serialising calls, a fresh browser context per call with a cookie/storage file `/tmp/pai-browser/storage_<user_id>.json` saved after each call. `navigate` returns the first 20 000 characters of body text and maps HTTP 400+ to a plain failure (`rate_limited` 429, `access_denied` 401/403, `page_not_found` 404/410, `site_error` 5xx with `retryable: true`, else `http_error`); this was added in 1.0.6 so block pages are not summarised as content. `fillForm` fills selectors with a 5 s per-field timeout, collects per-field errors, optionally clicks a submit selector and reports whether navigation happened, optionally saves a full-page screenshot under `/tmp/pai-browser`. `book` runs steps `fill`, `click`, `select`, `wait` sequentially and returns the final page text.

## 4. Implementation status

Partially Implemented. Verified: `plugin_registry/tests/plugins/browser_linux/test_browser_navigate_http_errors.py` (5 tests, `http_failure` only) passed 2026-12-11. Not tested: `navigate`, `fillForm`, `book`, Chromium start, storage state. The defects below were found by reading the manifest next to the code, not by running Playwright.

## 5. Known limitations (confirmed by reading; not executed end to end)

- **Parameter names do not match the manifest.** The code reads snake_case, the manifest (what the planner sees) declares camelCase, and the device adapter does no conversion: `browser.navigate.waitUntil` is ignored (code reads `wait_until`); `browser.fillForm.submitSelector` is ignored (code reads `submit_selector`), so a planned submit never happens; `browser.book.startUrl` is required by the manifest but the code does `params["start_url"]` and raises `KeyError`, so `browser.book` fails whenever the planner follows the manifest. `fill_form` (the pre-1.0.3 name) is still accepted as a capability alias.
- **`book` steps differ from the manifest.** The manifest enum is `navigate, fill, click, wait, screenshot` with `ms` for waits; the code handles `fill, click, select, wait` with `seconds`: `navigate` and `screenshot` steps are silently skipped, `select` is undeclared, and an unknown action does nothing without an error.
- **No URL policy.** `browser.navigate` and `startUrl` accept any scheme and host (including `file://`, loopback and cloud metadata addresses) and return page text to the plan; the only gate is the user's confirmation. The built-in web readers have an SSRF guard (`websearch/fetch.py`); this plugin has none. Consider a scheme allow-list and a private-address check.
- **Shared login state.** `user_id` defaults to `"default"` and no code in `pai_device` was found that injects it, so every caller on a device shares one persistent cookie jar in `/tmp` (needs verification of the invoke path). Cookies survive between requests by design; they are never cleared.
- Result text is untrusted web content flowing into later plan steps and the reply prompt; the generic taint rules in module 01 apply (web output is untrusted).
- `--no-sandbox` is used for container compatibility; combined with arbitrary URLs this weakens Chromium's isolation.
- No timeout on `book` steps beyond the 30 s navigation; a long flow holds the plugin lock and blocks every other browser call.

## Deep audit 2026-12-11

Read again (not run: `playwright` is not installed in the venv). `page.goto` receives the URL with no scheme or address check, so `file://` and internal addresses are reachable (bypassing the Files deny lists; navigation asks first), Chromium runs with `--no-sandbox`, and the shared per-`user_id` cookie jar is saved under `/tmp/pai-browser` with default permissions. Details and fixes: [server_plugin_adversarial_tests.md](server_plugin_adversarial_tests.md) section 8.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
| 2026-12-15 | 1.1 | `browser_linux` 1.0.9: descriptions for every capability and parameter, `fields` as a typed map (lint accepts typed `additionalProperties`), nullable result fields described as the code returns them | ISS-0346 |
| 2026-12-22 | 1.2 | browser 1.0.10: http(s) only, no loopback/private literal hosts unless `allow_private_hosts`, 0700 folder and 0600 cookie jars, jar name sanitised | ISS-0163 |

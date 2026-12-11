# Files Plugins (files, files_android, files_server)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-009 |
| Title | One `files.*` capability set, three implementations, owner-controlled folder rules |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented (`files` native and `files_server` Verified by tests and an adversarial run 2026-12-11, with the gaps in the deep-audit section; `files_android` not run) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [plugin_catalogue.md](plugin_catalogue.md), [device_plugin_state.md](device_plugin_state.md) (settings and enforcement), [manifest_and_schema.md](manifest_and_schema.md) |
| Implementation references | `plugin_registry/plugins/files/1.2.1/linux/` (`manifest.json`, C++ sources, `libpai_files.so`), `plugin_registry/plugins/files/1.1.2/android/` (Kotlin), `plugin_registry/plugins/files_server/1.1.2/linux/artifact/files_server_plugin.py` (842 lines), `src/pai/plugins/config_schema.py` (`READ_ONLY_BLOCKED`, `path_policy`), `src/pai/security/manager.py` (`_device_path_policy`), `src/pai/documents/index.py` (`FILES_PLUGIN_IDS`), `src/pai/planning/artifacts.py` (`FILE_PARAMETERS`, `LIST_PRODUCERS`), `tests/plugins/test_files_native_plugin.py`, `test_files_server_plugin.py`, `test_document_index.py` |

## 2. Problem

Users need the same file actions on a Linux desktop, an Android phone and a server, each in the language that platform runs, while
the owner decides which folders PAI may touch and whether it may change anything.

## 3. Current implementation

- **Ids**: `files` (Linux desktop, native C++), `files_android` (phones/tablets, Kotlin), `files_server` (server devices, Python). Same `files.*` capability ids; anything that follows the owner's folder rules must use `pai.documents.index.FILES_PLUGIN_IDS = ("files", "files_android", "files_server")`, never the id `files` alone (CLAUDE.md).
- **Capabilities**: all: `list, read, write, stat, delete, copy, move`. Linux and server also `grep, mkdir, hash, diff, du, archive, extract` (tar.gz); server also `read_many`. 13 of 14 (Linux), 14 of 15 (server), 6 of 7 (Android) ask first; `files.stat` is the one that does not. Parameters and the result fields are meant to match across platforms; `files.list` returns `entries` as a list of names with `details` carrying the tab text (server 1.1.0+); an `/entries/N` of that list is a file handle for file parameters.
- **Settings** (`configSchema`): Linux and Android `allowedPaths`, `deniedPaths`, `readOnly`, `indexDocuments`, `indexMaxFileMb`; server `allowedPaths` (default `/tmp/pai`, `/data/pai`), `deniedPaths` (SSH, GnuPG, AWS, kube, docker, gcloud, password store, keyrings), `readOnly`, `redactPatterns` (used by live logs and saved failure lines). Linux manifest `metadata.allowedRoots`: `~/Documents`, `~/Downloads`, `~/Pictures`, `~/Videos`, `~/Desktop`, `/tmp/pai`, `/data/pai`; server `/tmp/pai`, `/data/pai`.
- **Enforcement layers**: (1) backend `SecurityManager.authorize`: effective settings of that device replace the manifest roots, `deniedPaths` go to the scope, `readOnly` denies `files.write|delete|move|copy|mkdir|archive|extract`; (2) the device agent re-checks owner folders and the read-only switch before calling the plugin; (3) the plugin itself. `files_server` resolves every path with `realpath` first (a symlink cannot leave an allowed folder), keeps a hard deny list that no setting lifts (`/etc /proc /sys /root /boot /dev` and the usual secret folders), never enters symlinked folders in recursive listings, limits reads to 10 MiB (default 1 MiB), writes to 50 MiB and lists to 10 000 entries, and refuses unsafe archive members and moves of a folder into itself.
- **Server env**: `PAI_FILES_ROOTS` (set by the device agent from the owner's settings).
- Traces: `files.read` output and `files.write` `content` are masked by built-in rules in `observability/sensitive.py`; the files manifests declare no `sensitive` keys themselves.

## 4. Implementation status

Implemented. Verified 2026-12-11 (408 passed): `test_files_server_plugin.py` (25 tests: default folders, escape via `..` and symlinks, system/secret folders closed even with `/` allowed, limits, sorting/filters, read modes, grep, hash/diff/du, `read_many`, archive/extract safety, device result contract, manifest parity incl. "same confirmation rules and more"), `test_files_native_plugin.py` (7, runs against the built `libpai_files.so` 1.2.1), `test_document_index.py`. `files_android` Kotlin tests (`FilesPluginTest`, `FileOpsTest`, `FileJailSettingsTest`) were not run.

## 5. Known limitations

- `READ_ONLY_BLOCKED` is a fixed list of ids (7); a new mutating capability must be added by hand or `readOnly` will not block it server-side.
- Sensitive-result masking is not declared in the manifests; `files.read_many`, `files.grep`, `files.diff` (all return file text) are absent from the built-in masking defaults (`DEFAULTS` in `observability/sensitive.py` lists `files.read` and `files.write` only). Whether those results reach trace files unmasked needs verification.
- `files_android` has no `grep, mkdir, hash, diff, du, archive, extract`; a plan using them is only routable to Linux/server devices.
- Output shapes: 10 of 14 (Linux), 12 of 15 (server) capabilities declare `outputSchema`; the others are not checked while planning.
- `x-pai-kind: file` is unused; file parameters are hard-coded in `planning/artifacts.py`.

## Deep audit 2026-12-11

`files_server` 1.1.2 was run against traversal, symlink, hardlink, unicode, NUL, `/proc`, `/etc`, FIFO, sparse-huge and archive-slip inputs ([server_plugin_adversarial_tests.md](server_plugin_adversarial_tests.md), section 3): all path rules and archive protections held, except hardlinks (not detectable by `realpath`), PAI's own state (`~/.pai/state/device_token` is readable and shell start-up files writable when `~` is an allowed root) and `files.grep` with `regex: true` (exponential, stalls the agent). The device agent's `PathPolicy` was run separately (symlink, prefix, `..`, denied, readOnly for all seven mutating capabilities): holds; and its settings file fails open when corrupt (ISS-0039 device side CONFIRMED). The fail-open on the BACKEND lookup (the other half of ISS-0039) was not in scope here.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
| 2026-12-11 | 1.1 | `files_server` 1.1.4: `files.read_many` description says its `paths` must be written in the plan (a `files.list` entry list is refused) | Trace 6faad075: the planner passed `/entries` as `paths`, cost a 22 s replan |

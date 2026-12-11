# Shell Plugins (shell, shell_server)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-010 |
| Title | `shell.exec`: whitelisted commands without a shell, asked every time |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Partially Implemented (`shell_server` Verified; native `shell` untested; the backend plan-time check described in CLAUDE.md does not exist) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [plugin_catalogue.md](plugin_catalogue.md), [manifest_and_schema.md](manifest_and_schema.md); security module (consent binding, risk) |
| Implementation references | `plugin_registry/plugins/shell/1.0.2/linux/manifest.json` + `libpai_shell.so`, `plugin_registry/plugins/shell_server/1.0.0/linux/artifact/shell_server_plugin.py` (174 lines), `src/pai/planning/goal_decomposer.py` (`_check_precondition`), `src/pai/security/guards/plugin_guard.py`, `tests/plugins/test_shell_server_plugin.py` |

## 2. Problem

Running commands is the most powerful thing a plugin can do. The design limits it to a read-oriented whitelist, never hands the
text to a shell, and always asks the user.

## 3. Current implementation

- One capability, `shell.exec` (`command`, optional `cwd`, time limit), `permissions: [shell]`, `requireConfirmation: true`, `timeoutSeconds: 300` (server), a `commandPrefix` precondition on `command` with `allowedPrefixesRef: metadata.allowed_prefixes`, and a confirmation reason. CLAUDE.md: HIGH risk, asks every time or once per session for that exact command; bound to `command` (`consent.binding.BOUND_PARAMETERS`); not schedulable.
- **`shell_server`** (Python, server devices): the command is split with `shlex` and executed directly (no shell); characters `; & | < > $` backtick and newlines are rejected; the command must equal a whitelisted prefix or start with one followed by a space/tab; default list is read-only (ls, pwd, whoami, date, uptime, hostname, uname, df, du, free, ps, vmstat, iostat, cat, head, tail, wc, grep, find, stat, file, echo, `git status|log|diff|branch|show`, `systemctl status|list-units`, `docker ps|images|logs`); `PAI_SHELL_WHITELIST` (semicolon separated) REPLACES it; options that turn a read into a change are refused (`find -exec/-delete/-fprint...`, `git -c/--output/--ext-diff/--textconv...`, `docker --host/-H/--config/--context`); the working folder is home or `cwd` inside `PAI_SHELL_CWD_ROOTS`; limit 1 to 300 s with the process group killed; output cut at 200 KB; secret-looking values blanked.
- **`shell`** (native, desktop): same capability and the same metacharacter/prefix rule; its manifest whitelist (`metadata.allowedPrefixes`) is wider: it adds `top`, `htop`, `cp`, `mv`, `mkdir`, `xdg-open` and image viewers (`eog`, `eom`, `xviewer`, `display`, `feh`, `gpicview`, `gthumb`) to the read-only list. It is therefore able to change files through `cp`, `mv`, `mkdir` once the user confirms.
- Manifest key mismatch: the manifests spell the metadata key `allowedPrefixes` and the precondition ref `metadata.allowed_prefixes`.

## 4. Implementation status

Partially Implemented. `shell_server` Verified: `tests/plugins/test_shell_server_plugin.py` (8 tests: whitelisted command runs in default folder, metacharacters and unlisted commands refused, changing options refused, env whitelist replaces the default, `cwd` jail, timeout/missing program, secret blanking, "the manifest whitelist matches the code") passed 2026-12-11. Native `shell`: no test found in `tests/`, `device/tests` or the plugin folder (only a reference in `plugin_registry/tests/test_plugins.sh`, not run).

## 5. Known limitations

- **No backend plan-time check.** CLAUDE.md says shell capabilities enforce the whitelist "at both plan validation time and plugin invoke time". In the code read: `GoalDecomposer._check_precondition` is the only plan-time check, it has no caller, and it compares `precondition.type` with `"command_prefix"` while manifests declare `commandPrefix`; the router also passes `plugin_metadata` from `PluginInfo.metadata`, a field `PluginInfo` does not have, so `allowed_prefixes` would always be empty. `PluginGuard.check` (which reads `metadata.allowed_prefixes`) is never called and calls `plugin_manager.lookup_capability`, which does not exist. `pathInRoots`, `envPresent` and `consentFlag` preconditions have no backend enforcer either. Enforcement therefore rests on the device plugin at invoke time (verified for `shell_server` by its tests; not verified for native `shell`) plus the consent flow. Impact: a command that will be refused is still shown to the user for confirmation.
- Native `shell` whitelist includes mutating commands (`cp`, `mv`, `mkdir`); `find`/`git` option hardening is documented for `shell_server` only (whether the native library applies it is unknown, needs verification).
- Whitelist is prefix based: `cat` allows any file readable by the agent user (no path jail on `cat/head/tail/grep`; only `cwd` is jailed in `shell_server`). Server device plugin `files_server` has stronger path rules than `shell_server`'s read commands.
- The whitelist cannot be edited per device through the settings UI (`shell*` has no `configSchema`); it is an environment variable on the device (`PAI_SHELL_WHITELIST`).

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |

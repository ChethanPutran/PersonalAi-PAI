# Server-Device Plugins: Adversarial Test Results (2026-12-11)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-013 |
| Title | Adversarial inputs run against `files_server`, `shell_server`, `git_server`, `docker_server`, `system_server` (and `browser` read) |
| Module | [02 Plugin system](README.md) |
| Status | Audit record (findings open; no plugin or test was changed) |
| Implementation status | Verified (every case below says `ran` or `read`) |
| Owner | Plugin system |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [files_plugins.md](files_plugins.md), [shell_plugins.md](shell_plugins.md), [browser_plugin.md](browser_plugin.md), [plugin_catalogue.md](plugin_catalogue.md), [device agent deep audit](../03_device_management/device_agent_deep_audit.md) |
| Related ADRs | none yet |
| Implementation References | `plugin_registry/plugins/files_server/1.1.2/linux/artifact/files_server_plugin.py`, `shell_server/1.0.0/...`, `git_server/1.0.0/...`, `docker_server/1.0.0/...`, `system_server/1.0.0/...`, `browser/1.0.6/...`; tests `plugin_registry/tests/plugins/files_server` (25), `test_server_ops_plugins.py` (14), `test_shell_server_plugin.py` (8) |

## 2. Method

Each plugin module was loaded with `importlib` and driven in-process (`create_plugin(...).invoke(...)`) with temp directories
under the audit scratch folder (`PAI_FILES_ROOTS`, `PAI_GIT_ROOTS`, `HOME` pointed at temp dirs; a fake `docker` script on `PATH`
that only records its argument list). Nothing touched real user files, the network or Docker. Memory and ReDoS cases ran in
bounded child processes (address-space limit, timeouts). Baseline (when the audit ran, in `tests/plugins`: `test_files_server_plugin.py`, `test_server_ops_plugins.py`, `test_shell_server_plugin.py`): `60 passed in 3.04s`. Those tests now live in `plugin_registry/tests/plugins/<plugin_id>/`.

`browser` could not be run (`playwright` is not installed in the venv; nothing was installed); it is read only.
`files` (native `.so`, C++ in `plugin_registry/plugins/files/1.2.1/linux/src`) has no Python part and was not audited here.

## 3. `files_server` 1.1.2

Allowed roots come from `PAI_FILES_ROOTS` (set by the agent from the owner's settings) else `/tmp/pai`, `/data/pai`; a hard deny list
(`/etc /proc /sys /root /boot /dev` and the usual secret folders under `~`) applies after `realpath`.

| Case | Result |
|---|---|
| Read inside the root | ok |
| `root/../outside/secret.txt` (`..`) | refused `path_outside_allowed_roots` |
| Absolute `/etc/passwd`; with root widened to `/`: `/etc/hostname`, `/proc/self/status`, `/proc/self/environ`, `/sys/...`, `/dev/zero`; `files.grep` on `/proc/self` | refused `path_denied` |
| Symlink file to an outside file; symlink folder to an outside folder (list, write through it) | refused (realpath); nothing written outside |
| Unicode: NFD name for an NFC file; fullwidth dots `U+FF0E` for `..` | `file_not_found` (no normalisation, no bypass on Linux; a case/normalisation-insensitive filesystem was not tested) |
| NUL byte in the path | refused `bad_parameter` |
| `file.txt/.` | resolves to the file (ok, harmless) |
| Sibling that shares the prefix (`root-evil`) | refused (the `root + "/"` rule) |
| Hardlink inside the root to an outside file | ALLOWED: read returned the outside content and a write through it clobbered the outside file (`CLOBBER`). `realpath` cannot see hardlinks. Needs a pre-existing hardlink (the plugin offers no way to create one) |
| Root = HOME: `~/.ssh/id_rsa` | refused (`path_denied`) |
| Root = HOME: `~/.pai/state/device_token` (the agent's own credential), `~/.pai/plugin_config`, `~/.pai/pai-device.yaml` | NOT denied: read returned the token. Read also needs `requireConfirmation` (every `files.*` except `files.stat` asks) |
| Root = HOME: append to `~/.bashrc` (persistence) | ALLOWED (write asks first) |
| 5 GiB sparse file: `files.read` | `file_too_large`; `tail=5` returned `binary_file` (reads at most 10 MB) |
| 60 MB write | `content_too_large` (50 MB cap) |
| FIFO read | `not_a_file` |
| Zip with `../escape.txt`, `/abs_escape.txt`, a symlink entry, and `good/a.txt` | extracted 1, skipped 2; nothing outside the destination |
| Tar with `../tescape.txt`, a symlink to an outside folder, then `l/payload` | extracted 1 (inside the destination), skipped 2; outside folder unchanged |
| Delete/move the allowed root itself | refused `cannot_delete_root` / `path_outside_allowed_roots` |
| `files.grep` with `regex: true`, pattern `(a+)+$`, one line of `n` `a`s then `!` | 20 chars 0.08 s, 24 chars 1.29 s, 26 chars 5.31 s (about x4 per 2 characters). Limits are 200 pattern chars and 2000 line chars; the 15 s budget is checked only BETWEEN files, so one hostile line is unbounded. Because `re` holds the GIL, the agent's event loop stalled for the whole match (max gap 1.27 s vs 0.1 s expected, measured with a ticker in the same process) and a `to_thread` worker cannot be cancelled. `files.grep` asks first, but the pattern comes from the planner |

Settings enforcement (readOnly, deniedPaths, allowedPaths) is done by the AGENT before the call (`PathPolicy`, see the device audit), not by this plugin: `files_server` itself knows only the roots. If the settings file is unreadable the agent runs without readOnly/denied until the backend copy is fetched (device audit row 27, ISS-0039).

## 4. `shell_server` 1.0.0

Whitelist prefix + `shlex` + `Popen(argv)` without a shell. Forbidden characters: `; & | < > $ `` ` `` newline CR`.

| Case | Result |
|---|---|
| `ls; id`, `ls && id`, `ls | id`, `` ls `id` ``, `ls $(id)`, `ls > /tmp/x`, `ls\nid`, `ls\rid`, `echo $HOME`, `echo ${HOME}`, `ls id`, `echo hi #; id` | refused `command_not_whitelisted` |
| `lsx`, `LS`, `l\s`, `git  status` (two spaces), `git\tstatus` | refused; `ls\tid` is allowed but runs `ls` with arg `id` (exit 2) |
| `find . -exec/-execdir/-delete/-fprint/-fls/-fprintf`, `-ex"ec"` (shlex join) | refused `option_not_allowed`; `-ok ... ;` refused by `;` |
| `git -c ...`, `git --output=...`, `git -C /`, `git --git-dir`, `git --config-env` | refused (`command_not_whitelisted`: the prefix is `git status`, `git log`, ... so global git options cannot precede the subcommand) |
| `git log --output /tmp/o`, `git log -p --output=...`, `--ext-diff`, `--no-index` | refused `option_not_allowed` |
| Abbreviations: `git diff --outp=FILE`, `git log --outp FILE`, `git show --outp=FILE`, `--no-ind`, `--textc`, `--ext-d` | git rejected them (`command_failed`); no file was created. No abbreviation bypass found with this git version |
| `docker ps -H ...`, `--context x`, `--host=` | refused |
| cwd `..` escape, a symlink to an outside folder, `/`, a sibling | refused `cwd_outside_allowed_roots`; a subfolder is allowed |
| `cat <outside file>`, `cat ~/.ssh/id_rsa` (absolute path), `find <outside>`, `grep -r <outside>` | ALLOWED. Only the `cwd` is restricted; the arguments of `cat/head/tail/grep/find/stat/file/ls/du` are not. The private key text was returned unredacted (redaction has no key-block rule). The shell plugin therefore bypasses `files_server`'s deny list and allowed roots. `shell.exec` asks every time, pinned to the exact command |
| `cat /proc/<agent pid>/environ` (agent started with `FOO_ENCRYPTION_KEY`, `A_MY_PASSWORD`, DB URL, ...) | `FOO_ENCRYPTION_KEY=S3CR3T...` returned in the clear; the first `*PASSWORD=` entry was blanked and the greedy `\S+` then swallowed the rest of the NUL-separated block. Redaction is name-based, so secrets with other names leak |
| `git status` in a repository whose `.git/config` sets `core.fsmonitor = touch MARKER; echo` | EXECUTED: the marker file was created. `shell_server` does no repository hardening (the `git_server` plugin does). Needs a writable `.git/config` (for example through `files.write`, or a repository someone else prepared) |
| `cat /dev/zero` with a 900 MB address-space limit | `MemoryError`: `communicate()` buffers all output before the 200 KB cut; a normal-memory agent would grow until the 30-300 s limit |
| `cat /etc/hostname\x00` (NUL) | `ValueError: embedded null byte` out of `Popen` (NUL is not in `FORBIDDEN`); the adapter turns it into a `device_error` result |
| Redaction table | blanked: `password=`, `PASSWORD:`, `Authorization: Bearer x`, `--password x`, `client_secret=`, `token x`. NOT blanked: `-phunter2`, `mysql -pSECRET`, `https://u:pw@host`, `AKIA...`, `sk-...`, `ghp_...`, `ENCRYPTION_KEY=`, `cookie:`, PEM blocks |
| `date -s`, `hostname NAME` | on the default whitelist by prefix, so state-changing forms pass the prefix check (they fail without root; not run) |

## 5. `git_server` 1.0.0

Fixed argument list, `-c core.fsmonitor=false -c core.hooksPath=/dev/null -c core.pager=cat -c diff.external= ...`, `--no-ext-diff --no-textconv`, a sanitised environment (`GIT_CONFIG_GLOBAL=/dev/null`, `HOME=/nonexistent`).

| Case | Result |
|---|---|
| Repo config with `core.fsmonitor`, `diff.y.textconv`, `diff.external`, and a `post-checkout` hook, then `git.status/diff/log/show/branch` | none executed (fsmonitor, textconv, external diff, hook all absent) |
| Repo config `filter.x.clean = "touch MARKER; cat"` plus `.gitattributes` `f filter=x`, then the same five capabilities | EXECUTED (`git.status`, `git.diff`): the marker file was created. The clean filter runs when git hashes a changed tracked file. Not covered by the hardening list nor by the existing test `test_a_repository_cannot_make_git_run_its_own_programs` (it tests fsmonitor, hooksPath and diff.external only). `git.status` does not ask for confirmation |
| `ref` = `--output=/tmp/x`, `-p`, `HEAD --stat`, `$(id)`, `HEAD;id`, 300 chars, `@{-1}`, `refs/heads/../../x`, `..HEAD`, `HEAD..` | refused `bad_parameter` |
| `ref` = `HEAD:f`, `HEAD^{/x}`, `main...HEAD`, `stash@{0}` | accepted by validation (`HEAD:f` printed content; the others failed in git). Content of tracked files only |
| `file` = `../x`, `/etc/passwd`, `-x`, `a/../b`, NUL | refused |
| `file` = `:(top)f`, `:(attr:foo)f`, `:/` | accepted (git pathspec magic, repository scope only) |
| `grep` value `--output=/tmp/zzz` | accepted as the VALUE of `--grep=` (harmless) |
| Allowed root `outer/inner` where `outer` is the repository | `git.status` of `inner` returned `?? leak.txt` from `outer`: git walks up to the parent repository, outside the allowed root. `git.diff`/`git.log` would show tracked content from there too (no `GIT_CEILING_DIRECTORIES`, no check that the toplevel is inside a root) |

## 6. `docker_server` 1.0.0 (fake `docker`, argument list recorded)

| Case | Result |
|---|---|
| Container names `-rf`, `--all`, `a b`, `a;b`, `$(id)`, `web/../x`, Cyrillic `аbc`, NUL, 129 chars, `.hidden`, `_a`, `web:latest`, `../../etc` | refused |
| `web`, `web-1`, 128 chars, `123abc` | accepted, passed as a single argv element after the verb |
| `"web\n"` (trailing newline) | ACCEPTED: the pattern ends in `$`, which matches before a final newline; the recorded argv contained `web\n`. No injection (list argv) but the validation is looser than it reads; same for `since` `"5m\n"` |
| `since` = `--follow`, `1h; id`, `99999d` | refused |
| `ps name` = `--format=x`, `a b`, `x\ny` | refused |
| Redaction of logs | blanked: `password=`, `AWS_SECRET_ACCESS_KEY=`, `Authorization: Bearer`, `x-api-key:`, `pass=`. NOT blanked: `DATABASE_URL=postgres://u:pw@h/db` |
| Scope | start/stop/restart accept ANY container the agent's user can reach (including the backend and database containers of the same host); each asks first |

## 7. `system_server` 1.0.0

| Case | Result |
|---|---|
| `process.kill` pid `True`, `False`, `0`, `1`, `-1`, `-<pid>`, `"1"`, the agent's pid and parent pid | refused (`refused`: PID 1 or the agent) |
| pid `"abc"`, `None` | `missing_required_param` |
| pid `339731.9` (float) | `int()` truncates and the process (own, same user) was signalled; `"٣"` (Arabic-Indic digit) parsed as 3; `2**70` `process_not_found`; `"339731 "` `process_not_found` |
| Another user's pid (`2`, root) | `permission_denied` (owner check) |
| signals `STOP`, `USR1`, `9`, `0` | refused; `TERM`, `KILL`, `HUP`, `INT` (and `SIG` prefix, lower case) accepted |
| Race and scope | owner check then `os.kill` (pid reuse window); any same-user process can be signalled, including the agent's own children (terminal shells) and any other service run by the same user; asks every time |
| `network.check` `127.0.0.1:<open port>` | `reachable: true`, latency 0.3 ms; `169.254.169.254` accepted as input: no private/link-local guard, so it is a TCP reachability probe of the device's internal network and metadata address (asks first) |
| `network.check` host `a b`, `a;b`, `-x`, 300 chars, `::1`, `[::1]` | refused (`::1` also refused: the pattern excludes IPv6 literals) |
| `system.disk` `path` `/root` vs `/root/nope`, `/etc/shadow` | `ok` vs `file_not_found`: existence oracle for denied paths (no contents) |
| Redaction in `process.list` | blanked: `--password x`, `--api-key x`, `Authorization: Bearer`. NOT blanked: `-phunter3`, `https://u:pw@h`, `ENCRYPTION_KEY=`. The list shows every user's processes (own-user filter is not applied), command lines cut at 200 characters AFTER redaction |

## 8. `browser` 1.0.6 (read only)

- `_navigate` and `_book` pass the URL to `page.goto` with no scheme, host or address check (`browser_plugin.py` 99-116, 212-252): `file:///...` would return a local file's text (`inner_text("body")`, 20 000 characters) and `http://169.254.169.254/` or localhost services are reachable, bypassing the `files_server` deny list. Navigation asks first and shows the URL. Not run (no playwright).
- Chromium starts with `--no-sandbox` and `--disable-dev-shm-usage` (line 60).
- One cookie/session jar per `user_id` (default `"default"`) is saved to `<output_dir>/storage_<user_id>.json` with `output_dir` default `/tmp/pai-browser` created with the default mode: cookies for every visited site persist and are readable per umask. `user_id` comes from the request parameters (not in the manifest schema); a value with `..` fails because the `storage_..` path component does not exist.
- Parameter names: the code reads `params["start_url"]` and `params.get("wait_until")` while the manifest declares `startUrl` and `waitUntil` ([browser_plugin.md](browser_plugin.md) already records the `book`/`fillForm` mismatch).

## 9. What the tests do and do not cover

Existing tests cover: path rules and traversal for `files_server`, whitelist/metacharacter/option/cwd refusals for `shell_server`, git/docker name and ref refusals, fsmonitor/hooksPath/diff.external for git, pid and signal rules for `process.kill`. Not covered, found here: grep regex cost, hardlinks, PAI's own state files, shell argument paths, shell git hardening, `git` clean filters, parent-repository discovery, unbounded shell output, trailing-newline validation (`$` vs `fullmatch`), redaction cases (key blocks, URL credentials, short flags, env-style names), `network.check` internal addresses, browser URL schemes. Suggested fixes follow in section 10 and in [PAI-DEV-010 section 6](../03_device_management/device_agent_deep_audit.md).

## 10. Recommended fixes

1. `files.grep`: drop `regex: true` or run the match with a per-line/per-file time budget in a killable worker; check the budget inside the line loop.
2. `shell_server`: run `git` through the `git_server` hardening or refuse git subcommands there; stream output with a hard cap instead of `communicate()`; resolve path-like arguments against the files policy or document that only cwd is restricted; add PEM-block and `-p<secret>` redaction.
3. `git_server`: disable `filter.*` (refuse repositories whose config defines `filter.`, `core.askPass`, `include`), set `GIT_CEILING_DIRECTORIES`, and verify `rev-parse --show-toplevel` is inside an allowed root; extend the existing test with a clean filter.
4. `files_server`/`git_server`/shell: add PAI's own state directory (`$PAI_HOME`, `~/.pai`) and shell start-up files to the hard deny list; refuse files with more than one hard link for writes.
5. Use `re.fullmatch` (or `\Z`) for `NAME`, `SINCE`, `REF`, `UNIT`, `HOST`; add NUL to `FORBIDDEN`.
6. `network.check`: refuse loopback, link-local and private ranges unless the owner allows them.
7. `browser`: allow only `http(s)`, reuse the SSRF guard of `pai/websearch/fetch.py` ideas on the device, create the output directory 0700 and the state file 0600.

## 11. Implementation Status and Verification

Verified by running (2026-12-11): sections 3 to 7. `browser` is read only (section 8). The numbers quoted (1.29 s, 5.31 s, 1.27 s gap) come from this machine and will vary; the growth rate is the finding.

## 12. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial adversarial test record | Second-pass audit of the design docs system |
| 2026-12-22 | 1.1 | shell_server 1.0.3 (path arguments, streamed output cap, private keys), files_server 1.1.12 (`~/.pai`, rc files, hard links), git_server 1.0.4 (parent repository) | ISS-0160, ISS-0161, ISS-0162 |

**Change 2026-12-22 (low-severity issue pass):** ISS-0167: `fullmatch` for the docker name / since, git ref and system host / unit patterns; NUL in a shell command is refused (docker_server 1.0.4, git_server 1.0.5, system_server 1.0.3, shell_server 1.0.4). ISS-0168 left open (network.check loopback is a product decision).

# File path resolution (folder names and aliases to real device paths)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-015 |
| Title | File path resolution: choosing the device and turning "Downloads", "Documents", "root" and the user's own named folders into an absolute path |
| Module | [02 Plugin system](README.md) |
| Status | Proposed (steps 1 and 2 built) |
| Owner | Chethan |
| Created | 2026-12-14 |
| Last Updated | 2026-12-14 |
| Version | 1.10 |
| Related Documents | [PAI-PLG-009](files_plugins.md), [PAI-PLG-007](device_plugin_state.md), [PAI-SEC permissions and scopes](../08_security/permissions_and_scopes.md), [goal decomposition](../01_orchestration/dag_planner/task_graph_design.md), [resource ordering](../01_orchestration/dag_planner/resource_locking.md) |
| Related ADRs | none |
| Implementation References | Planned: `src/pai/files/resolver.py`, `src/pai/security/scopes/filesystem.py`, `src/pai/security/manager.py`, `src/pai/planning/goal_decomposer.py`, `prompts/planning/goal_decomposition/`, `device/src/pai_device/` (known folders report), the Android `files` plugin. Today: `FilesystemScope.evaluate`, `infer_device_home`, `SecurityManager._device_path_policy` |

## 2. Problem Statement

A user says "check in Downloads", "list my Documents" or "show the root folder". The planner (a model) copies that word into
the `path` parameter: `files.list {"path": "Downloads"}`. Nothing in PAI turns it into a path on the device that will run the
step, and the model has no way to know the layout of a phone (Android has no fixed absolute path the model can guess:
`/storage/emulated/0/Download`, `/sdcard/Download`, the app's private folder, a work profile, an SD card).

Evidence, trace `9975b9cb` (14 Dec 2026, phone `15bd198e`, plugin `files_android`): the plan was `files.list {path: "Downloads"}`;
`task_runner.authorize` denied it with "Path is outside allowed roots". Cause, read in the code:

1. `FilesystemScope.evaluate` (`src/pai/security/scopes/filesystem.py`) builds every target with `Path(p).expanduser().resolve(strict=False)`.
   A relative `Downloads` is resolved against the working directory of the BACKEND process (a container: `/app/Downloads`), not the device.
2. The allowed roots are the owner's per-device folders, else the manifest `metadata.allowedRoots`. For Android these are the
   app's own folders under `Android/data/com.example.pai_mobile/files`. A public folder such as Downloads is not in them unless the owner added it.
3. The message the user and the model get ("outside allowed roots") names neither the resolved path nor the allowed roots, and the
   corrected request is planned again from scratch with the same relative path (the trace shows a re-plan that changed nothing useful).

The same gap affects every file consumer: documents, transfers (`transfer.send path`), watches (log paths), the live log channel,
and anything following the owner's folder rules (`pai.documents.index.FILES_PLUGIN_IDS`).

## 3. Goals and Non-Goals

### Goals
- A folder name or alias the user says ("Downloads", "Documents", "Pictures", "root", "home", "DCIM", "SD card") resolves to an absolute path on the TARGET device, in code, not by the model.
- Never resolve against the backend's file system or working directory.
- When an alias exists on the device but is not allowed, say exactly that, with the path and the setting to change, and never widen access by itself.
- The planner is shown the device's real folders and allowed roots, so it writes a path or an alias that resolves.
- One place does the work; the planner, verifier, authorization, schedules and agents all use it, for every plugin that takes a path (not only Files).
- The device is chosen by a deterministic ladder (named, saved place, requester, only candidate, ask), never by load, and never silently when ambiguous (5.9).
- The user can name their own folders ("my PAI project folder") once; the backend keeps them as places (5.10).

### Non-Goals
- No change to the folder rules: allowed and denied folders, read-only and the system-folder deny list stay the real boundary. A resolved path goes through them unchanged.
- No fuzzy or model-based matching of names ("the folder where I keep taxes"). Aliases and exact (case-folded) names under known folders only.
- No automatic grant of Android storage permission; the existing permission prompt stays the owner's decision.
- No default device for file requests (owner decision): an ambiguous request is asked.
- Not a file search (that is `document.search` / `files.list` with a pattern).

## 4. Current Implementation

| Piece | What it does today | Gap |
|---|---|---|
| `FilesystemScope.evaluate` | Expands `~` with the device home (`infer_device_home`, read from the owner's own settings) and resolves everything else on the backend | Relative paths resolve on the backend |
| `SecurityManager._device_path_policy` / `_manifest_filesystem_roots` | Roots = what the owner allowed for the device, else the manifest's `allowedRoots` | Android default roots are app-private folders only |
| `GoalDecomposer._resolve_device` | Picks the device for a step | Does not look at paths |
| Planner prompt `goal_decomposition` v1.3.9 | Describes `files.*` parameters | Names no folders, no roots, no alias rule |
| Device reports | Per-plugin permission states (PAI-PLG-007), `device_info` | No report of known folders or storage roots |
| `files_server` | Paths inside `/tmp/pai`, `/data/pai` + owner additions | Server has fixed roots, so aliases are rarely needed there; "root" still ambiguous |

A search of `TODO.md`, `design_docs/` and `docs/` found no design or task for this (the TODO item "Aliases and case" in the resource-ordering block is about conflict detection only).

## 5. Proposed Design

### 5.1 Known folders (device report)
Each device reports a `known_folders` map as part of its plugin state (same channel and trust level as the permission report: owner only, advisory for display and resolution, never an authorization):

```
known_folders: {
  "home":      {"path": "/home/pai",                       "exists": true},
  "downloads": {"path": "/storage/emulated/0/Download",    "exists": true},
  "documents": {"path": "/storage/emulated/0/Documents",   "exists": true},
  "pictures":  {...}, "dcim": {...}, "music": {...}, "videos": {...},
  "root":      {"path": "/storage/emulated/0",             "exists": true}
}
```
- Android: `Environment.getExternalStoragePublicDirectory(...)` and the primary external storage directory; also lists extra volumes (SD card) as `volumes: [...]`.
- Linux / server: XDG user dirs (`xdg-user-dir`, falling back to `~/Downloads`...), `home`, and for a server device the first allowed root as `root`.
- The reported `home` also places the owner's own `~` folders (allowed and denied) in the backend's folder check, when the owner's entries name no absolute home (`device_home_from`). It adds no folder, `/` is ignored, and the device checks its own rules again.
- A model-visible value is never taken from device text unchecked: paths are bounded, must be absolute, and a name must be one of the fixed alias keys above (a `StrEnum` `KnownFolder`). Unknown keys are dropped.
- Stored per device (`device_plugins` state, next to `permissions`), refreshed on connect and when the device says it changed.

### 5.2 Resolver (`pai.files.resolver`)
A pure function with typed input and output (Pydantic models, no I/O):

`resolve_path(text, device_folders, allowed_roots, denied) -> ResolvedPath | PathProblem`

Rules, in order:
1. Absolute path: kept as is (normalised, no `..`), still checked later.
2. `~` or `~/x`: the device home from `known_folders.home` (else the existing `infer_device_home`).
3. A saved place of the user on that device (5.10), then an alias at the start, case-folded and with a small synonym table ("download", "downloads", "my documents", "docs", "photos" to `pictures`, "camera" to `dcim`, "sd card" to the first extra volume, "storage" to `root`; "root" means the top allowed root of the device, 5.10), optionally followed by `/sub/path`: replaced by the folder's absolute path. `..` segments are refused.
4. A relative path with no alias: joined to the FIRST allowed root of that device only when exactly one root fits (`/x` under it exists in the report or no report exists); otherwise a `PathProblem(ambiguous)` listing the candidates. Never joined to the backend's working directory.
5. Result carries `source` (`absolute|home|alias|root_join`), the alias used and the folder key, for traces and the confirmation dialog.

`PathProblem` codes: `unknown_folder` (device does not report it), `folder_missing`, `ambiguous`, `not_allowed` (resolved, but outside the allowed roots or in a denied one; carries the resolved path and the roots), `needs_permission` (Android storage permission missing), `invalid`.

### 5.3 Where it runs
1. **Planning** (`GoalDecomposer._normalize_tasks`, like `_resolve_device`; only when the step's device is already fixed, see 5.9, because the system otherwise picks the device at run time): for each path parameter (`PATH_KEYS` plus `paths`, `x-pai-kind: file` parameters) of a step whose capability is a `files.*`-style consumer, resolve against the step's target device; store the resolved value in the plan (the original text is kept in `metadata["path_resolved"]` for the plan view). A `PathProblem` at plan time becomes plan feedback (see 5.5), not a silent failure.
2. **Authorization** (`SecurityManager.authorize`): resolve again, from the device's trusted report, before building the scope request, so a relative path never reaches `FilesystemScope` and the scope check works on the absolute path. Hand-built specs, schedules and agent tool calls are covered here. `FilesystemScope` stops calling `.resolve()` on a path that is not absolute (it denies it as `path_not_absolute`).
3. **Device**: unchanged; it re-checks the folder rules on its own.

The trusted inputs are the device report, the owner's folder settings and the manifest; nothing the model wrote is trusted to widen a root.

### 5.4 Allowed versus known
Resolution never grants access. When `downloads` resolves to a folder outside the allowed roots the result is `not_allowed` and the message is plain: "Downloads on your phone is /storage/emulated/0/Download, which Files is not allowed to use. Add it in the Files plugin settings." (wording through `pai.tasks.user_errors`, stable code + hint like plugin operations). The app can offer the setting; the owner decides. Android: `needs_permission` points at the existing storage-permission prompt.

### 5.5 What the planner sees
- A short block, only when the goal or retrieval touches a files capability: the target device's known folders and allowed roots (paths, not file names), e.g. `Folders on "MobilePhone": downloads = /storage/emulated/0/Download (allowed), documents = ... (not allowed)`. Bounded (about 400 tokens), device-reported text escaped like any other data.
- Prompt rule (new `goal_decomposition` version, `_meta.yaml` variables, tests): "for a folder the user names, write the alias (`downloads`, `documents`, `root`) or a path inside a listed folder; never invent an absolute path".
- On a `PathProblem` the plan feedback names the allowed roots, so the corrected plan differs. A path denial at run time (`not_allowed`) is NOT replanned (a denial is never worked around); the user gets the message of 5.4.

### 5.6 Other consumers
`transfer.send`, `watch.create`, log channels and `document.index` call the same resolver at their entry points, so "send my Downloads/report.pdf to the laptop" and "watch the log in Documents" work the same way. Each device resolves its own paths (a transfer has a source and a destination device).

Built (step 8): these are not device plugins, so the task manager's step 2b does not cover them. Each service takes a `path_placer` (`SecurityManager.place_device_path`, which uses the roots, reported folders and home of the Files plugin installed on THAT device) and calls `pai.files.place_path` at its entry point, after it has checked the device is the user's own. `~` is left to the device; a transfer's destination is *lenient* (a name that cannot be placed stays as written for the device, only an unusable path is refused) because a relative destination has always meant "inside the device's own folder". Placing grants nothing; the device re-checks its own folder rules. `document.index` takes no path from the user, so it is not a consumer.

### 5.7 Security
- Aliases are fixed keys; paths from the device are validated absolute and bounded; `..` and NUL refused; symlinks stay a device-side matter (the device resolves and re-checks).
- The resolver never reads the backend file system; no backend path appears in any result.
- A resolved path is what the confirmation dialog, the audit log and the consent binding (`BOUND_PARAMETERS`) see, so a remembered grant pins the real path, not the word "Downloads".
- Device report is advisory for resolution: a lying device can only mislead its own owner's requests, and the folder rules (owner settings, manifest, device-side check) still decide access.
- A planner-supplied alias cannot select another user's or device's folders: resolution uses the step's own authorised device.

### 5.8 When the Files plugin is off or not installed

Read from `CapabilityRouter` (`_user_enabled_plugin_ids`, `_device_enabled_plugin_ids`, stage `not_enabled_by_user`); not yet run against a live stack.

What happens today: the router offers `files.*` only to a user who enabled the plugin AND only on devices where it is installed and enabled (a fresh install is disabled until `POST /plugins/{id}/enable`). The planner never sees the capability, so "check in Downloads" cannot produce a `files.list` step; the user gets a model-written reply, or the plugin-disabled message if a step is built by hand.

Rules of this design:
1. **No resolution without an enabled plugin.** The resolver runs only for a step whose plugin is enabled on the step's device. For a disabled plugin it does nothing and never falls back to guessing a path.
2. **No folder block in the prompt.** The planner folder block (5.5) is added only when a `files.*` capability is shown, so a disabled plugin costs no prompt tokens.
3. **A plain answer instead of improvising.** When a goal looks like a file request (an alias from the table, "files", "folder", "list/open/send my ...") and no files plugin is enabled on any of the user's online devices, the planner is told which plugin families exist but are off or not installed, and where (`MobilePhone: files not installed`, `catanzaro: files_server installed, off`). It then answers with a `chat.reply` that says what to turn on ("Files is off on your phone: turn it on under Plugins"), and does not substitute another capability (the camera case in trace `5a93a47d` launched an app instead). Code: an "unavailable capability families" hint from `CapabilityRouter` (it already knows the reason per device), shown only for such goals; stable code `plugin_disabled` / `plugin_not_installed` through `user_errors.py`. The answer is text only: nothing is enabled for the user.
4. **Reporting is not enabling.** A device may report `known_folders` while the plugin is off (useful for the message and for the settings screen). Resolution never uses a report to turn anything on or to widen a root; enabling stays the owner's explicit action.
5. **Which plugin.** "Files enabled" means any of `FILES_PLUGIN_IDS` (`files`, `files_android`, `files_server`) on the step's device, never a hard-coded `files`. A plan that mixes devices checks each step's own device.
6. **Enabled but not usable.** Enabled and online, but the storage permission is missing: `needs_permission` (5.2). Enabled but the device is offline: the router's existing "no online devices" reason is shown; paths are not resolved.
7. **Schedules and agents.** A schedule created while the plugin is on and run later with it off fails at run time with `plugin_disabled`; the resolver is not consulted. `ScheduleValidator.preflight` should refuse a file step whose plugin is off now.

Tests to add: disabled plugin gives no `files.*` in the shown set and no folder block; a file-like goal with the plugin off gets the "turn it on" reply and no other capability; resolution is not attempted for a disabled step; a known-folders report from a disabled plugin enables nothing; per-device mixed plan; schedule preflight.

### 5.9 Choosing the device, the plugin and the path ("what is in my Downloads folder?")

One sentence needs three decisions, each depending on the one before: device, then plugin, then path. What the code does today (read, not run):

| Stage | Where | Behaviour today |
|---|---|---|
| Planner names a device | `GoalDecomposer._resolve_device` | Only from the step's optional `device` field; an unknown or non-offering device is a plan error the model fixes. With no field: `None` (the system picks later). |
| Candidates | `CapabilityRouter.resolve` | Devices where the plugin is installed AND enabled and the user allowed the capability; sorted by (pinned device first, `_score`, `device_id`). |
| Pick | `DeviceSelector.select` (from `TaskManager._run_planned`, step 2, BEFORE authorization) | Takes `targets[0]`. No question is ever asked. |
| Ranking | `CapabilityRouter._score` | Only camera/microphone (phones) and browser/desktop/screenshot (desktops) score; for `files.*` every device scores 0, so the tie-break is the alphabetical `device_id`. |
| Requester | `requester_device` | Passed to `DeviceSelector.select`, but only the shadow resource scorer reads it (`resource_routing`, default off). |

Consequence: with a phone and a laptop both running a files plugin and no `device` in the plan, "my Downloads" goes to whichever `device_id` sorts first, not to the device the user holds, and nobody is asked. The device is also only known at run time, after planning.

#### 5.9.1 Two kinds of capability

| Kind | Meaning | Device choice |
|---|---|---|
| **Data-bound** | The step has a path or place parameter (`x-pai-kind: file`, `PATH_KEYS`, a saved place): files, documents, transfer, watch and log tails, `shell` cwd, git roots, camera/screen `outputPath`, browser downloads | A question of MEANING: the data lives on one device. Resource scoring and load never apply. |
| **Location-free** | Any device could do it (a browser job, a transcription) | A question of CAPACITY: the existing router score and, when on, resource routing decide. |

The kind is derived from the manifest (a path/file parameter makes a capability data-bound), not from the plugin id, so every plugin that uses files gets the same treatment.

#### 5.9.2 The device ladder for data-bound steps (new `pai.files.targeting`)
Candidates = the router's targets for the capability (installed, enabled, online, allowed), minus devices that need a remote-use switch the owner has not turned on (`remote_access_denial`, except for the requesting device). First match wins:

1. **Named in the goal**: "on my laptop", "from my phone". Match by device name, then by kind ("laptop", "phone" against `device_type`). Two devices of that kind = ask. A named device that is not a candidate gets the reason (offline, plugin off, switch off) and is never replaced silently.
2. **A saved place** that belongs to one device ("my pai project folder", 5.10): the place fixes the device.
3. **The requesting device** (`context.source_device_id`), if it is a candidate: "my Downloads" said on the phone means the phone.
4. **The only candidate.**
5. **Otherwise ask**: a new outcome `NeedsDeviceChoice(candidates)` ends planning of that step with a `chat.ask` ("Your phone or your laptop?", options = device names). The answer is a normal clarification turn that names the device.

There is NO "default device for file requests" setting (owner decision, 2026-12-14): an ambiguous request is asked each time. A requester that has the plugin off while another device has it on is asked, never switched silently ("Files is off on your phone. Use your laptop?", 5.8).

Examples: "list my laptop's downloads" from the phone = rule 1, and the laptop's remote-use switch must be on (otherwise the message names it). "List downloads" from the phone, files on both = rule 3, the phone. The same from the web (no files there) with two files devices = rule 5, ask.

The pick is stored on the step (`preferred_device`, `metadata["device_chosen_by"]` = `named|place|requester|only|asked`) so the run-time selector keeps it and the trace shows why. The ladder runs in the decomposer for steps whose device it can fix, and again in `TaskManager` before `select` for any unpinned data-bound step (schedules, agents, hand-built plans). `DeviceSelector` also prefers the requester among equal scores for every capability (a general tie-break change that fixes the alphabetical pick; flag-free, tested; flagged for owner review because it changes existing routing).

#### 5.9.3 Location-free steps
Unchanged: router ranking, then shadow or `on` resource routing (`resource_routing`), which only ever chooses among targets that are equivalent for the user's intent.

#### 5.9.4 Plugin and path
- **Plugin:** no separate choice. A device has one files plugin id; the ladder already required it enabled there. If a device ever reports two, the router's first wins and the trace records both.
- **Path:** the resolver of 5.2, against the chosen device only, at plan time when the device is already fixed, and always at authorization time (after `select`, where the device is known). The same word can mean two folders on two devices, so the path is never resolved before the device is fixed. One step is one device: a listing is never merged across devices; "on all my devices" is one step per device, each approved on its own.

#### 5.9.5 Edge cases

| Case | Behaviour |
|---|---|
| Request from the web or another device with no files plugin; two devices have it | Ask which device. |
| Requester has it, user says "on my laptop" | Laptop (named wins). |
| Candidate offline, or remote-use switch off on a non-requesting device | Not a candidate; the message names the reason (existing wording). |
| Alias or place missing on the chosen device | `folder_missing` naming the device; the other device is not tried. |
| Voice request | A device choice is a question, so it may be answered by voice; approvals stay in the app. |
| Schedules and agents | Nobody to ask: an unpinned data-bound step with more than one candidate is rejected at creation (`ScheduleValidator.preflight`: "choose a device"); an agent's tool call must carry a device. |

Tests to add: requester wins over the alphabetical order (two files devices, requester second by id); named beats requester (by name and by kind; two of one kind asks); a place fixes the device; single candidate; ambiguous gives `chat.ask` with the device names and the answer plans the named device; requester with plugin off and laptop on asks; a pinned device is kept by `TaskManager`; plan-time resolution only when pinned, authorization-time always; location-free steps still use scoring; schedule preflight; `device_chosen_by` in the trace; no default-device setting exists.

### 5.10 Places: names the user defines ("my PAI project folder")

The backend cannot know that "my pai project folder" is `/home/chetan/pai` on the laptop. The user tells it once; it is remembered as a **place**.

**Model** (`Place`, Pydantic; table `user_places`, repository; NOT free-text memory): `id`, `user_id`, `name` (case-folded for matching, unique per user and device), `device_id`, `path` (absolute, on that device), `created_by` (`user|suggestion_confirmed`), `created_at`, `last_used_at`. A name may exist on several devices (each its own place); using it then needs the device named or asked (5.9.2).

**Creation** (owner decision, 2026-12-14: the user may ask, or the assistant may suggest):
1. **The user asks**: "remember my PAI project folder as /home/chetan/pai on my laptop", an app folder picker, or choosing an entry of a listing ("call this one 'taxes'"). Only the user's own message or action creates one; text from a tool, a web page, a file or an assistant turn never does (same rule as `MemoryGuard`: it does not feed a preference).
2. **The assistant suggests**: after the user refers to a folder by path repeatedly, or after a successful step on a path the user typed, the assistant may offer ("Save /home/chetan/pai as 'pai project' on your laptop?"). A suggestion is a proposal only: nothing is stored until the user confirms in the app or in chat (a confirmation, never a spoken yes by voice). Declining is remembered for that path (not asked again for 30 days). The proposed path comes from the user's own request or an already-authorised step, never from model-invented text.
3. Validation at creation: absolute, no `..`, inside the device's allowed roots, not in a denied folder, the device belongs to the user. Re-checked on EVERY use (the folder rules may have changed); a place that is no longer allowed gives `not_allowed` with the setting to change, and is kept (not deleted).

**Lookup order** in the resolver (5.2): a user's place (device-scoped) first, then the fixed aliases, then the device's known folders, then relative-to-root. A place may be followed by a sub-path ("pai project/src/main.py").

**Planner view**: the place NAMES for the chosen or candidate devices (bounded, escaped), never the paths; the model writes the name, code maps it. A name the model invents that is not a place falls through to aliases and then to `unknown_folder` with the list of the user's places in the message.

**Management**: `GET/POST/DELETE /places` (owner only, someone else's = 404, audited), a `/places` slash command (list, rename, forget), and a section in the app's Files settings. Quotas (for example 50 per user). Deleting a device deletes its places. Places are the owner's only and are never shared or exported by other features.

**"Root"** is not a universal word: `/` on Linux is normally a denied system folder, `/storage/emulated/0` on Android. "Root" therefore means the top of what this device lets PAI see (its first allowed root, else the device's reported `root`), and the answer states the real path.

#### 5.10.1 Not only the Files plugin
The resolver is a core component (`pai.files`, used by the decomposer and `SecurityManager.authorize`), driven by the manifest's `x-pai-kind: file` and `PATH_KEYS`, not by plugin id. First callers: Files. Then documents (`document.index|read` on a device path), `transfer.send` (source and destination are resolved on their own devices), `watch.create` and log tails, `shell` cwd (still inside `PAI_SHELL_CWD_ROOTS`), `git_server` roots, camera/screen `outputPath`, browser downloads. A plugin that takes a path only has to mark the parameter.

### 5.11 When the name is not found: a bounded search, not a walk by the model

If 5.2 to 5.10 find nothing (no place, no alias, no reported folder; for example "check the Desktop folder" on a device that never reported one), the model must not guess a path, and it should not wander folder by folder either. A model-driven walk costs one planner call per hop (5 to 25 s each in the 14 Dec traces), puts untrusted file names in front of the model at every step, and can end up in folders the user never meant. Instead: **code searches, the model chooses among real results, the user decides when it is ambiguous.**

**Order of fallbacks**
1. Resolve without guessing (5.2, 5.10).
2. **One bounded, read-only search step** (below).
3. The model picks from the candidates the search returned (it can only choose a path that is in the result):
   - one match: use it and say which one;
   - several: ask ("Desktop in /home/amy or in /data/old?") with `chat.ask`;
   - none: say so and offer one level deeper, or ask the user for the path.
4. **Staged planning is the fallback for a second look** (`plan.continue`, `orchestrator.staged_planning`), capped at 2 hops, only for read-only steps, never for a write, move or delete. The earlier listing arrives as the existing bounded, escaped DATA block and is tainted, so what the model plans next asks again, once only.
5. **Remember the find**: when the user confirms the folder, the assistant may suggest saving it as a place (5.10, suggestion with confirmation), so the search happens once.

**The search step.** `files.list` already takes `recursive`, `pattern`, `type` and `limit` (seen in plans and plugin descriptions; the manifest must be read to confirm the exact parameter names before building). The search is one `files.list` step from the top allowed root: folders only, name matching the wanted word (case-folded), depth-limited, capped. If the manifest cannot express a depth limit or a stop-after-N, add them to the plugin (a new plugin version, per the version policy) rather than moving the loop into the model. The limits are settings in `config.yaml` (names fixed at build time), enforced by the planner checks and again on the device:

| Limit | Default |
|---|---|
| Depth | 4 levels from the start folder |
| Entries returned | 20 folders |
| Time | 15 s per search |
| Search steps per request | 2 |
| Staged hops | 2 (`staged_planning_max_stages`) |

**Boundaries**
- Only inside the device's allowed roots; denied and system folders are skipped, never listed or entered (the device applies its own folder rules, as always).
- Read-only and low risk (listing). A search never writes, moves or deletes, and no capability that asks first runs during a search.
- Android: only inside what the user has granted. If the wanted folder is not in a granted area the answer says so; it does not search around the grant.
- Results are untrusted data (a file name can carry text aimed at the model): boundary-wrapped, bounded, escaped, never put in the instruction part of a prompt. A path the model proposes must be one of the returned candidates (checked in code).
- The search runs on ONE device, chosen by the ladder of 5.9; it never fans out across devices.
- It is announced in the plan ("looking for a folder named Desktop") so the user sees why a listing ran, and it appears in the trace as `path.search` with the candidates and why one was picked.

Tests to add: a name no source resolves triggers one search step and not a model walk; a single hit is used and named in the reply; several hits give a `chat.ask` with the real paths; no hit gives the plain message; the depth, entry, time and per-request caps stop it; denied folders and folders outside the roots never appear in results; a model that proposes a path not in the candidates is refused; a file name containing an instruction does not change the plan; the confirmed folder is offered as a place; a live-model check with a fake device tree.

## 6. Design Alternatives

| Alternative | Decision |
|---|---|
| Tell the model the absolute paths and let it write them | Partly: it is shown them (5.5), but not trusted: it still can mistype, and schedules, agents and hand-built specs bypass the prompt. Resolution in code is the guarantee. |
| Hard-code Android paths on the backend | Rejected: layouts differ (SD card, work profile, OEM, Linux XDG renames); the device knows. Used only as the fallback when no report exists (`/storage/emulated/0/<Name>`), marked low confidence in the trace. |
| Let the device resolve | Considered: the device must still validate, but the backend needs the answer earlier (scope check, confirmation text, planner feedback). The device remains the second check. |
| Make Downloads/Documents allowed roots by default on Android | Separate decision for the owner; this design makes the denial understandable and does not change defaults. May be offered as a one-tap suggestion in the app. |
| Default device setting for file requests | Rejected by the owner: ask each time when ambiguous. |
| Let the model walk the tree hop by hop | Rejected as the main method: one planner call per hop (5 to 25 s), untrusted names in the prompt each time, and it can wander. Allowed only as the capped staged fallback after a bounded code search (5.11). |
| Fuzzy or model-based folder matching | Rejected for now (non-goal): unpredictable and unsafe for write and delete. |

## 7. Implementation Plan

| Step | Task | Status |
|---|---|---|
| 1 | `KnownFolder` enum, `KnownFolders` and `ResolvedPath` / `PathProblem` models, `pai.files.resolver` with unit tests (alias table, `~`, relative, `..`, ambiguity) | Done (2026-12-14): `src/pai/files/`, `tests/files/test_resolver.py` |
| 2 | `FilesystemScope`: refuse non-absolute, resolve through the resolver in `SecurityManager.authorize`; fixes the backend-cwd bug; test with the trace's case | Done (2026-12-14): `FilesystemScope` places names through the resolver; `SecurityManager.resolve_path_parameters` and `TaskManager` rewrite the parameters before authorization; `tests/security/test_filesystem_named_paths.py` |
| 3 | Store `known_folders` per device (report route, repository, migration), `GET` for the owner | Done 2026-12-14: `KnownFoldersReport`, `DeviceModel.known_folders`, `POST/GET /devices/{id}/known-folders`, `SecurityManager._device_known`; `tests/files/test_known_folders_report.py`, `tests/server/test_known_folders_api.py` |
| 4 | `pai-device` (Linux / server) reports known folders | Done 2026-12-14: `device/src/pai_device/known_folders.py` (XDG `user-dirs.dirs` parsed, only existing dirs, no `root`), sent after the WS `connected` frame and again only when changed (`device/tests/test_known_folders.py`). Not run on a real device yet |
| 5 | Android: report known folders and volumes (Kotlin `KnownFoldersProbe`, Dart `KnownFoldersReporter`, `test/device/known_folders_reporter_test.dart`) | Written, NOT built or run: no Flutter/Android SDK was available and it was never on a phone |
| 6 | Decomposer normalisation + plan feedback on `PathProblem`; planner folder block; new prompt version and `tests/prompts/` | Done (2026-12-14): prompt `goal_decomposition` v1.3.10 (FOLDERS section), `pai.files.prompt.folders_block`, `GoalDecomposer.folder_facts` / `_folder_map` / `_place_paths`, `SecurityManager.device_folders`; a name is resolved while planning when the step's device is known, an unresolvable one is plan feedback. Until step 3 the facts are the owner's allowed folders plus marked platform defaults. `tests/planning/test_folder_paths.py`, `tests/prompts/test_goal_decomposition_folders.py` |
| 7 | User-facing messages and hints for each `PathProblem` code (`user_errors.py`); app shows "add this folder" | Backend done 2026-12-14: `PathProblem.tag()` (`[path:<code>]`) on the denial, `user_errors` rules `path_unknown_folder` / `path_ambiguous` / `path_invalid`, the outside-the-allowed-folders hint now says to add the folder in the plugin settings; `tests/files/test_placer.py` fails for any code without a message. The app's "add this folder" button is NOT built (needs a Flutter change and a phone) |
| 8 | Use the resolver in `transfer`, `watch`, channels, `document.index` | Done 2026-12-14 for `transfer.send` (source path on the source device, destination on the destination device), `watch.create` (log path) and `log.tail` channels (`SecurityManager.place_device_path`, `pai.files.placer`; `tests/files/test_placer.py`, `tests/transfer`, `tests/watch/test_watch_folder_names.py`, `tests/channels/test_service.py`). `document.index` needs nothing: it indexes uploads or the Files plugin's own scan, never a path the user typed |
| 9 | Plugin-off handling (5.8): unavailable-families hint from the router, planner reply, schedule preflight | Not started |
| 10 | Places (5.10): model, table, repository, `/places` routes, slash command, app section, suggestion flow with confirmation | Not started |
| 11 | Device choice (5.9): `pai.files.targeting`, requester-first tie-break in `DeviceSelector`, `NeedsDeviceChoice` ask, `device_chosen_by` in traces, schedule preflight | Not started | Done 2026-12-14 except the pieces below: `pai.files.targeting` (`choose_device`, `is_data_bound`), the ladder in `GoalDecomposer._device_for_data` (asks through `ClarificationNeeded`), `device_chosen_by` on the step, `TaskManager._pin_data_bound_device` for unpinned steps, the requester-first tie-break in `DeviceSelector`, goal matching by device NAME as well as kind (`device_hint.device_named_by_name`). Tests: `tests/files/test_targeting.py`, `tests/planning/test_device_hint.py`, live `tests/planning/live/test_path_resolution_live.py` (14 pass). NOT built: saved places as rule 2 (step 10), the plugin-off requester question (step 9), the remote-use-switch filter on candidates, the schedule preflight |
| 12 | Bounded folder search (5.11): confirm `files.list` parameters, add depth/stop-after limits if missing, settings, `chat.ask` on several hits, `path.search` trace, place suggestion | Not started |
| 13 | Live planner check on the Downloads / Documents / root goals (`tests/planning/live`) | Not started |

## 8. Implementation Status

Steps 1 and 2 are built: the resolver (`pai.files`), the scope fix (a folder name is placed on the device, never under the backend's working directory) and the parameter rewrite before authorization. A model also writes folder words with a leading slash ("/Downloads"); the resolver reads such a word as the alias unless the path lies inside an allowed root. Live check against Qwen3-32B with a fake Android phone and a fake Linux laptop (`tests/planning/live/test_path_resolution_live.py`): downloads and documents resolve on both devices. Step 6 is built too: with the folder block the real model writes `root` for "the root folder" (it wrote "/" before). One live case is still an expected failure until its step exists: a device named in the goal (the model does not pin it; needs the ladder, 5.9). The rest is not started; steps 4 and 5 need a device.

## 9. Testing and Validation

Planned:
- `tests/files/test_resolver.py`: every alias and synonym per platform, case folding, `~`, sub-paths, `..` and NUL refused, ambiguity, missing folder, not-allowed with the roots in the result, never reading the real file system.
- `tests/security/test_filesystem_scope.py`: a relative path is never resolved against the backend; the trace-9975b9cb case (`Downloads` on a phone with app-private roots) gives `not_allowed` with the resolved path and the roots, and `Downloads` with the folder allowed passes.
- `tests/planning/`: the decomposer resolves aliases per step device; two devices in one plan resolve differently; a `PathProblem` becomes plan feedback and a retry differs; a denial is not replanned.
- `tests/prompts/`: the folder block appears only for file goals, is bounded and escaped.
- `device/tests/`: known folders from XDG, fake home, hostile values dropped.
- Live: goals "check in Downloads", "list Documents", "show the root folder" against the real planner model.

## 10. Known Limitations and Future Work

- A device that has not reported (old app, offline at connect) falls back to the platform defaults with low confidence; the denial message says the layout is a guess.
- Several volumes (SD card, work profile) need an explicit choice; the first version asks the user ("which one?") through `chat.ask`.
- Windows and macOS folder names are not covered.
- A Linux app older than ISS-0485 reports no home: with only `~` entries its home folders are refused until the owner adds a full path or updates the app.
- Case folding is lexical; a case-sensitive file system with two names differing in case is left to the device.
- Places are per device; "the same folder on my phone and laptop" is two places with one name (named or asked each time).
- Whether a suggestion should also be offered after a successful `transfer` destination is open.
- The built-ins of step 8 place the path inside the service, AFTER the user approved the step, so the confirmation dialog and a remembered grant (`BOUND_PARAMETERS`) still see the word the plan wrote ("Downloads/report.pdf"), not the absolute path. Device-plugin capabilities do not have this gap (step 2b runs before authorization). Closing it means resolving builtin path parameters before `authorize`.
- Step 7's "add this folder" button in the app is not built; the message and hint already name the setting.
- Step 11 leaves four pieces of 5.9.2 for later: (1) rule 2 (a saved place fixes the device) needs places (step 10), `choose_device` already takes `place_device`; (2) a requester that HAS the Files plugin switched off while another device has it on is still routed to the other device silently when it is the only candidate (the question "Files is off on your phone. Use your laptop?" is step 9); (3) candidates are not yet filtered by the remote-use switch, so a device whose owner switch is off can be offered and is then refused at authorization with the existing message; (4) `ScheduleValidator.preflight` does not yet reject an unpinned data-bound step with several candidates: at run time such a step fails with `device_choice_needed` (plain message) instead of being refused when the schedule is created.
- The name match (`device_named_by_name`) is a word-boundary phrase match on `on|in|at|from|of <device name>` (never `to <name>`); a name spelled differently is not matched and falls through to the requester rule.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-30 | 1.10 | The Linux desktop app reports its folders; the reported home places the owner's `~` folders in the scope check | ISS-0485 |
| 2026-12-14 | 1.9 | Step 11 built: the device ladder for steps with a path parameter (named, requester, only candidate, otherwise ask), requester-first tie-break in `DeviceSelector`, run-time pin in `TaskManager`, goal matching by device name | Implementation |
| 2026-12-14 | 1.8 | Steps 7 (backend messages per path problem code) and 8 (`transfer.send`, `watch.create`, log channels place folder names through `SecurityManager.place_device_path`) built | Implementation |
| 2026-12-14 | 1.7 | Step 4 built: `pai-device` reports known folders to `POST /devices/{id}/known-folders` | Implementation |
| 2026-12-14 | 1.6 | Step 5 written: the Android app reads its public folders (`pai/known_folders` channel) and posts them to `/devices/{id}/known-folders` on start, resume and sign-in, only when changed; not compiled or run (no SDK) | Implementation |
| 2026-12-14 | 1.5 | Step 6 built (planner folder block, prompt v1.3.10, plan-time resolution and feedback); live check: the "root folder" case now passes | Implementation |
| 2026-12-14 | 1.4 | Added 5.11 (bounded search when a name is not found); steps 1 and 2 built, with the live-model test `tests/planning/live/test_path_resolution_live.py` | Owner question; implementation |
| 2026-12-14 | 1.3 | 5.9 rewritten (data-bound vs location-free, device ladder, no default device); 5.10 added (user-defined places, suggestions need confirmation); resolver is for every path-taking plugin | Owner decisions: places may be asked for or suggested; no default device |
| 2026-12-14 | 1.2 | Added 5.9, choosing device, plugin and path (read from `DeviceSelector`, router ranking and `TaskManager`) | Owner question |
| 2026-12-14 | 1.1 | Added 5.8, behaviour when the Files plugin is off or not installed | Owner question |
| 2026-12-14 | 1.0 | Initial design (proposed) | Trace `9975b9cb`: "Check in Downloads" denied with "outside allowed roots"; no component resolves folder names |

## 12. References

- [Files plugins](files_plugins.md), [Device plugin state](device_plugin_state.md), [Permissions and scopes](../08_security/permissions_and_scopes.md), [Resource ordering](../01_orchestration/dag_planner/resource_locking.md)
- `src/pai/security/scopes/filesystem.py`, `src/pai/security/manager.py` (`_device_path_policy`, `_manifest_filesystem_roots`), `plugin_registry/plugins/files/1.1.2/android/manifest.json` (`allowedRoots`)
- ISSUES.md: ISS-0292

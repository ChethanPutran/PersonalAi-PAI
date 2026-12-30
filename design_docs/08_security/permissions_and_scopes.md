# Permissions and Scopes

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-005 |
| Title | Permission registry, manifest resolution and scope evaluators |
| Module | [08 Security](README.md) |
| Status | Approved (as built), with defects recorded below |
| Implementation status | Partially implemented (network scope cannot allow anything today) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_pipeline.md](authorization_pipeline.md), [risk_registry_and_policies.md](risk_registry_and_policies.md), [../02_plugin_system/plugin_architecture.md](../02_plugin_system/plugin_architecture.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/permissions/` (`registry.py`, `declaration.py`, `validator.py`), `security/scopes/` (`evaluator.py`, `filesystem.py`, `network.py`, `device.py`, `generic.py`), `security/manager.py:101-122, 304-352`, `authorization/context.py` (`ScopeContext`) |

## 2. Problem Statement

A manifest lists permissions as plain resource names (`"filesystem"`, `"camera"`). The server must turn them into concrete, checkable
requirements and confine each call to folders, hosts or devices the user and server allowed, not the model.

## 3. Goals and Non-Goals

### Goals
- Unknown resources deny; every permission has a declaration with a risk and a scope kind.
- Filesystem calls stay inside the allowed roots and outside denied folders.
- Device-scoped permissions only run on the device the server selected.

### Non-Goals
- Enforcement on the device itself (module 03); `load_system_permissions` reads what the device user granted, per plugin (`declaration.py:60-101`), and is advisory server-side.

## 4. Current Implementation

### Registry
`PermissionRegistry.register_defaults` (`registry.py:77-95`) declares 14 permissions, each `"<resource>.<action>"` with one action:
`filesystem.read` (low), `filesystem.write` (high), `network.request` (medium), `device.control` (high), `system.execute` (critical),
`shell.execute` (high), `camera.control` (medium), `microphone.control` (high), `screen.read` (high), `input.control` (high),
`clipboard.read` (medium), `server.read` (low), `process.control` (high), `notifications.send` (medium). `register` rejects names whose resource or
action is not an enum member or that duplicate (59-69). `PermissionValidator.validate` raises on unknown names or a missing plugin id.

### Manifest resolution (`security/manager.py:304-312`)
For each manifest resource the pipeline takes the FIRST registered declaration whose resource prefix matches and uses its single action.
`filesystem` therefore always resolves to `filesystem.read`, `camera` to `camera.control`, `process` to `process.control`. `tests/security/test_manifest_permissions_resolve.py` asserts every shipped manifest resource resolves and
its action is known to the role policy.

Consequence: a manifest cannot express "write". Write-class risk for shipped plugins comes from the static capability registry
(`files.write` HIGH); a third-party capability not in that registry and declaring `filesystem` is classified from `filesystem.read` (low) and
not raised by the action rule or `OriginPolicy`. It still needs consent (`DefaultDenyPolicy`), and a remembered grant is bound to its parameters by default.

### Scopes (`scopes/evaluator.py:14-19`)
Chosen by the declaration's first scope kind: `filesystem`, `network`, `device`; anything else is `GenericScope`, which always allows.

- `FilesystemScope`: checks every path-like parameter (`path`, `outputPath`, `source`, `destination`, `other`, each entry of `paths`) (`filesystem.py:6-14`). The
  resource id must equal the given path. No path: allowed only if the manifest does not require one (`filesystem_path_optional`, set at
  `manager.py:316-317`). No roots: deny. Roots and denied folders are resolved with `Path.resolve(strict=False)` after `~` expansion against the
  device's home when it can be inferred from the owner's own entries (`infer_device_home`), else the home the device reported (`device_home_from`, ISS-0485); a path is allowed only equal to or under a root and not under a denied
  folder (68-72). Unplaceable `~/x` exclusions block every path ending in that tail (61-67).
  Roots come from the caller, else the user's per-device settings, else the manifest `allowedRoots` (`manager.py:325-330`); never from parameters.
- `DeviceScope`: the target device must be in `allowed_devices` (`device.py:6-9`). Server code adds only the device the `DeviceSelector` chose
  (`ScopeContext.with_device`, `context.py:31-40`).
- `NetworkScope`: needs an http(s) URL (from the resource id or the `url` parameter, which must agree) and a host that equals or is a subdomain of an
  entry of `network_hosts` (`network.py:6-22`).

### Defect: network scope never allows
No server code fills `ScopeContext.network_hosts` (`ScopeContext.from_execution_context` reads it from execution metadata, and a search of `src/pai` outside the
security package finds no writer; `allowed_devices` is set by the scheduler, devices routes and `with_device`). Separately, the scope requires a `url`
parameter. Checked 2026-12-11: `NetworkScope.evaluate` with `{"host": "example.com", "port": 443}` returns `allowed=False, "Network permission requires a url"`.
The shipped `system_server` capability `network.check` declares `network` with parameters `host`, `port`, `timeout`, so it is denied for everyone
by the authorization pipeline (fail closed, but a functional bug). Not run end to end; needs verification against a live stack.

### Limitations and known issues
- Backend path resolution follows the server's filesystem (symlinks on the server, not the device); the device re-checks with its own filesystem.
- `MANIFEST_PERMISSION_MAP` and `SENSITIVE_PERMISSIONS` (`declaration.py:12-39`) cover only 11 resources; `permissions_from_manifest_strings` silently ignores unknown strings. The authoritative path is the registry lookup in `manager.py`, which denies unknown resources.
- `server`, `process`, `shell` resources use the `device` or `generic` scope kinds (`generic` for `shell.execute`): no extra scoping beyond consent and binding.

## 5. Proposed Design

None.

## 6. Design Alternatives

Declare the action in the manifest (`permissions: ["filesystem:write"]`) so risk and `OriginPolicy` see it. Not implemented; would need
`manifest_models.py` and `manifest.schema.json` to change together (per CLAUDE.md).

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Registry and scope evaluators | Done | `permissions/`, `scopes/` |
| 2 | Supply `network_hosts` and accept host/port capabilities | Done 2026-12-22 (config `security.authorization.network_hosts`, default empty = deny) | `network.py`, `manager.py` |
| 3 | Action-aware manifest permissions | Not started | `manager.py:308-312` |

## 8. Implementation Status

Partially implemented. Filesystem and device scopes Verified by `tests/security/test_filesystem_home.py` (6), `test_scope_selected_device.py` (2),
`tests/consent/test_preflight_device_scope.py`, `test_security.py` (out-of-scope path denied, resource/parameter mismatch denied),
`test_system_permissions_per_plugin.py` (4); all in the 153-pass run. Network scope has no test; see the defect.

## 9. Testing and Validation

Add: a pipeline test where a `network`-permission capability with host/port parameters is allowed when the server config lists the host.

## 10. Known Limitations and Future Work

See sections 4 and 6.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-22 | 1.1 | `NetworkScope` accepts a `host` (+ optional `port`) as well as a `url`, validates both, and reads its allowlist from `security.authorization.network_hosts` (`SecurityManager` fills `ScopeContext.network_hosts`; empty = deny, `"*"` = any host). Tests `tests/security/test_network_scope.py` (ISS-0008) | `network.check` was always denied |

## 12. References

`CLAUDE.md` (Files plugin ids, folder rules); [../02_plugin_system/capability_discovery.md](../02_plugin_system/capability_discovery.md).

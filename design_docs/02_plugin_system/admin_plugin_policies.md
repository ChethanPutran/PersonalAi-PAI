# Admin plugin policies ("Enabled for new users", "Ask before each use")

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-017 |
| Title | Admin plugin policies: a built-in plugin switched on for new accounts, and any plugin asking before each use |
| Module | [02 Plugin system](README.md) |
| Status | Implemented |
| Owner | Chethan |
| Created | 2026-12-17 |
| Last Updated | 2026-12-17 |
| Version | 1.0 |
| Related Documents | [PAI-FE-011 UI redesign](../13_frontend/ui_redesign.md) (board AdminPluginDetail), [permissions and scopes](../08_security/permissions_and_scopes.md), [task references / taint](../01_orchestration/dag_planner/task_references_design.md), [plugin lifecycle](plugin_lifecycle.md) |
| Related ADRs | none |
| Implementation References | `src/pai/plugins/policies.py`, `src/pai/storage/models.py` (`PluginPolicyModel`), `src/pai/tasks/manager.py` (`gate`, `apply_authorization`, `_confirm_gate`), `src/pai/security/manager.py` (`confirmation_info`, `grant_agent_tools`), `src/pai/scheduler/validation.py` (`preflight`), `src/pai/api/routes/system.py` (`/system/plugins/{id}/policy`, `/system/plugin-policies`, `admin_create_user`), `src/pai/api/routes/auth.py` (register), `src/pai/api/admin/static/js/views/plugins.js`, `js/plugins_model.js` |

## 2. Problem Statement

The admin plugin page board (AdminPluginDetail) shows two switches per plugin that the backend did not have (ISS-0372):

- **Enabled for new users**: every built-in plugin (agent, web_search, notes, maps, documents) was off for each new
  account until that person, or an admin per account, turned it on. A server whose users all need notes had to switch it on
  account by account.
- **Ask before each use**: whether an action asks first came only from the capability's risk, its manifest and the user's
  remembered approvals. An admin could not say "this plugin always asks", for example on a shared server.

## 3. Goals and Non-Goals

Goals:
- An admin marks a built-in plugin "Enabled for new users": accounts created from then on start with it on. Existing
  accounts are never changed.
- An admin marks any plugin (built-in or device) "Ask before each use": every action of that plugin asks the person, for
  that run only, whatever would otherwise have answered for it.
- The policy only TIGHTENS. It never removes an approval a manifest, the risk registry or the user's grants require, and
  never allows anything a deny refuses.
- Both changes are admin only and audited.

Non-goals:
- Switching a DEVICE plugin on for new accounts (it needs an install on each device, which only the owner may allow).
- Per-account or per-device policies (the per-account switch already exists: the Users card).
- A policy that removes a confirmation.

## 4. Current Implementation

- **Storage:** table `plugin_policies` (`plugin_id` primary key, `enabled_for_new_users`, `ask_each_use`, `updated_by`,
  `updated_at`), created by `create_all` like every table. No row = both off.
- **Service:** `PluginPolicyService` (`pai.plugins.policies`) reads the rows once and keeps them in memory; `set()` writes
  first, then updates the copy. `asks_each_use(plugin_id, capability)` looks the policy up under the task's plugin or, for a
  backend capability, its built-in family (`builtin_registry.get(cap).plugin_id`). It is **fail-closed**: while the table
  cannot be read, every plugin action asks.
- **New accounts:** `apply_new_account_defaults` runs inside the account's own transaction in `POST /auth/register` and the
  admin `POST /system/users`, switching on (`UserPluginRepository.set_enabled`) every plugin marked "Enabled for new users"
  that is still a registered built-in plugin. A failure is logged and the account is created without them.
- **Ask before each use**, in the order a task meets it:
  1. `TaskManager.gate`, used by planned steps (`run`) and single actions (`execute_action`: agents), stamps the runtime task `metadata.admin_asks_each_use = true` (server-set; a plan can only add it,
     which only tightens).
  2. `apply_authorization`: the task inherits no pre-approval, and an ALLOW (no approval needed, a remembered grant, a
     pre-approval) becomes APPROVAL_REQUIRED with the reason "Your admin asks for approval each time this plugin is used."
     A built-in that never asks on its own pauses the same way; an opted-in built-in keeps asking with that reason.
  3. `_confirm_gate`: neither a pre-approval nor a standing grant answers for the task.
  4. `SecurityManager.confirmation_info`: scopes `[once]`, no parameter binding, no agent tools, `admin_asks_each_use: true`
     on `ConfirmationInfo`, so the app and web dialogs offer "just this once" only; `grant_from_confirmation` refuses a broader
     scope against those scopes.
  5. `grant_agent_tools` never grants such a capability for the agent's session.
  6. `ScheduleValidator.preflight` refuses it ("your admin asks for approval each time this plugin is used"), both when a
     schedule is saved and when it fires.
- **API (admin only):** `GET /system/plugin-policies`, `GET /system/plugins/{id}/policy`, `PUT /system/plugins/{id}/policy`
  `{enabled_for_new_users?, ask_each_use?}` (extra keys refused; unknown plugin 404; "Enabled for new users" on a device
  plugin 422). Every change is audited as `plugin_policy_changed` with before and after.
- **Admin panel:** the plugin page's About card (quiet look) and the plugin dialog (HUD) show both switches
  (`plugins_model.policySwitches`); "Enabled for new users" is disabled for a device plugin. On a development server a row
  opens the Plugin Lab instead, so the switches are not shown there.

## 5. Proposed Design

As built (section 4).

## 6. Design Alternatives

- **Reuse taint (`tainted_inputs`)** to force the ask: rejected, because the dialog would claim untrusted content was in the
  parameters. A separate key gives the right reason and the same once-only rules.
- **Config file setting** instead of a table: rejected, because admins change it from the panel and it must survive a reload
  without a restart.
- **Fail open on an unreadable table**: rejected; an outage must never switch a safety policy off silently.

## 7. Implementation Plan

Done in one change (this document's PR).

## 8. Implementation Status

Implemented. Not run against a live stack with real devices.

## 9. Testing and Validation

- `tests/plugins/test_plugin_policies.py`: the service (stored, built-in family lookup, fail-closed), the task gate (allow,
  remembered grant, pre-approval, off again), the gate skipping pre-approval and grants, the dialog (once only, reason, no
  agent tools), agent session grants, schedule preflight, and over HTTP: admin only (403), 404 / 422, new accounts (register
  and admin create) get the default and existing ones do not, audit event, a device plugin cannot be on for new users.
- `tests/consent/test_admin_ask_each_use.py`: through the real TaskManager and SecurityManager: an action that never asks
  pauses once-only with the reason, an "always" grant is refused, a remembered "always" and a pre-approval do not answer,
  turning the policy off restores both.
- `tests/admin/js/plugins_model.test.mjs`: `policySwitches`.

## 10. Known Limitations and Future Work

- The switches are not shown on a development server's plugin rows (they open the Plugin Lab).
- A schedule saved before the policy was turned on stays listed; it is refused each time it fires.
- The policy is cached per process; several backend processes would each need a reload (PAI runs one).

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-17 | 1.0 | First version: both policies, API, admin switches, tests (closes ISS-0372). |
| 2026-12-23 | 1.1 | The policy also holds for an agent's own tool calls: one `TaskManager.gate` for both paths (ISS-0410). |

## 12. References

- Board AdminPluginDetail (PAI quiet look mockup).
- [ISSUES.md](../ISSUES.md) ISS-0372.

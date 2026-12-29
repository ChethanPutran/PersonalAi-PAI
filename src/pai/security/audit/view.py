"""Read side of the audit log for the admin Audit log screen (PAI-SEC-014).

Turns the stored :class:`AuditEvent` records into plain rows (who, what, on what, outcome), filters and pages them,
newest first. Pure code: names for ids (accounts, devices) come in through a :class:`AuditNames` the route builds.

What a row may carry: the event's own fields and the SCALAR values of its metadata (already ids, counts and reasons;
an authorization's redacted request is a mapping and is left out), minus any key that looks like a secret. Nothing
here adds data the event did not hold.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .models import AuditEvent, AuditEventType

AUDIT_PAGE_MAX = 200
AUDIT_EXPORT_MAX = 10_000  # the whole in-memory log (InMemoryAuditRepository.MAX_EVENTS)
_TEXT_MAX = 300
_SECRET_KEY = re.compile(r"pass|secret|token|api[_-]?key|credential|hash|cookie|authorization", re.IGNORECASE)
_SCALARS = (str, int, float, bool, type(None))


class AuditCategory(StrEnum):
    """What an audit row is about; the screen's segments."""

    USERS = "users"
    DEVICES = "devices"
    PLUGINS = "plugins"
    SETTINGS = "settings"
    ACCESS = "access"  # approvals, consent grants, authorization denials, terminals, channels
    RUNS = "runs"  # executions, schedules, admin test runs
    OTHER = "other"


class AuditOutcome(StrEnum):
    """The decision an event records, when it records one."""

    ALLOWED = "allowed"
    DENIED = "denied"
    NONE = "none"


class AuditTargetKind(StrEnum):
    """What the row's target names."""

    USER = "user"
    DEVICE = "device"
    PLUGIN = "plugin"
    SETTING = "setting"
    TASK = "task"
    CAPABILITY = "capability"


# Per-task bookkeeping every run writes several times; hidden unless the admin asks for routine events.
ROUTINE_TYPES = frozenset(
    {
        AuditEventType.EXECUTION_STARTED,
        AuditEventType.EXECUTION_COMPLETED,
        AuditEventType.POLICY_MATCHED,
        AuditEventType.AUTHORIZATION_ALLOWED,
        AuditEventType.APPROVAL_REQUESTED,
        AuditEventType.CONSENT_AUTO_APPROVED,
        AuditEventType.PREFLIGHT_DECISION,
    }
)

_TYPE_CATEGORY: dict[AuditEventType, AuditCategory] = {
    AuditEventType.PLUGIN_ENABLED: AuditCategory.PLUGINS,
    AuditEventType.PLUGIN_DISABLED: AuditCategory.PLUGINS,
    AuditEventType.PLUGIN_TRUST_CHANGED: AuditCategory.PLUGINS,
    AuditEventType.PLUGIN_EXECUTION_BLOCKED: AuditCategory.PLUGINS,
    AuditEventType.REMOTE_INSTALL_REQUESTED: AuditCategory.PLUGINS,
    AuditEventType.REMOTE_INSTALL_DENIED: AuditCategory.PLUGINS,
    AuditEventType.DEVICE_REMOTE_ACCESS_CHANGED: AuditCategory.DEVICES,
    AuditEventType.DEVICE_LOG_STREAMING_CHANGED: AuditCategory.DEVICES,
    AuditEventType.DEVICE_RESOURCE_REPORTING_CHANGED: AuditCategory.DEVICES,
    AuditEventType.DEVICE_TERMINAL_CHANGED: AuditCategory.DEVICES,
    AuditEventType.DEVICE_SIGN_IN_CODE_ISSUED: AuditCategory.DEVICES,
    AuditEventType.MANAGED_SERVER_CHANGED: AuditCategory.DEVICES,
    AuditEventType.WATCH_FAILURE_CONTEXT_CHANGED: AuditCategory.DEVICES,
    AuditEventType.UPDATE_INSTALLED: AuditCategory.DEVICES,
    AuditEventType.UPDATE_FAILED: AuditCategory.DEVICES,
    AuditEventType.UPDATE_ROLLED_BACK: AuditCategory.DEVICES,
    AuditEventType.UPDATE_REQUESTED: AuditCategory.DEVICES,
    AuditEventType.USAGE_LIMIT_CHANGED: AuditCategory.USERS,
    AuditEventType.PASSWORD_RESET_CODE_ISSUED: AuditCategory.USERS,
    AuditEventType.TWO_FACTOR_ENABLED: AuditCategory.USERS,
    AuditEventType.TWO_FACTOR_DISABLED: AuditCategory.USERS,
    AuditEventType.TWO_FACTOR_RECOVERY_CODES: AuditCategory.USERS,
    AuditEventType.TWO_FACTOR_RESET: AuditCategory.USERS,
    AuditEventType.TWO_FACTOR_LOCKED: AuditCategory.USERS,
    AuditEventType.SESSIONS_ENDED: AuditCategory.USERS,
    AuditEventType.AUTHENTICATION_SUCCESS: AuditCategory.USERS,
    AuditEventType.AUTHENTICATION_FAILURE: AuditCategory.USERS,
    AuditEventType.SECURITY_CONFIGURATION_CHANGED: AuditCategory.SETTINGS,
    AuditEventType.EXECUTION_STARTED: AuditCategory.RUNS,
    AuditEventType.EXECUTION_COMPLETED: AuditCategory.RUNS,
    AuditEventType.EXECUTION_FAILED: AuditCategory.RUNS,
    AuditEventType.PLAN_AUTO_RESUMED: AuditCategory.RUNS,
    AuditEventType.SCHEDULE_RUN: AuditCategory.RUNS,
    AuditEventType.SCHEDULE_SKIPPED: AuditCategory.RUNS,
    AuditEventType.SCHEDULE_DENIED: AuditCategory.RUNS,
    AuditEventType.SCHEDULE_FAILED: AuditCategory.RUNS,
}

_TYPE_LABEL: dict[AuditEventType, str] = {
    AuditEventType.AUTHORIZATION: "Authorization",
    AuditEventType.PLUGIN_ENABLED: "Enabled plugin",
    AuditEventType.PLUGIN_DISABLED: "Disabled plugin",
    AuditEventType.EXECUTION_STARTED: "Started",
    AuditEventType.EXECUTION_COMPLETED: "Completed",
    AuditEventType.EXECUTION_FAILED: "Failed",
    AuditEventType.DEVICE_REMOTE_ACCESS_CHANGED: "Changed remote access",
    AuditEventType.DEVICE_LOG_STREAMING_CHANGED: "Changed live logs",
    AuditEventType.DEVICE_RESOURCE_REPORTING_CHANGED: "Changed resource reporting",
    AuditEventType.WATCH_FAILURE_CONTEXT_CHANGED: "Changed watch failure lines",
    AuditEventType.DEVICE_TERMINAL_CHANGED: "Changed terminal access",
    AuditEventType.DEVICE_SIGN_IN_CODE_ISSUED: "Created a device sign-in code",
    AuditEventType.MANAGED_SERVER_CHANGED: "Changed cloud server",
    AuditEventType.TERMINAL_OPENED: "Opened terminal",
    AuditEventType.TERMINAL_CLOSED: "Closed terminal",
    AuditEventType.TERMINAL_DENIED: "Terminal refused",
    AuditEventType.CHANNEL_OPENED: "Opened live channel",
    AuditEventType.CHANNEL_CLOSED: "Closed live channel",
    AuditEventType.CHANNEL_DENIED: "Live channel refused",
    AuditEventType.USAGE_LIMIT_CHANGED: "Changed monthly limit",
    AuditEventType.PASSWORD_RESET_CODE_ISSUED: "Issued password reset code",
    AuditEventType.TWO_FACTOR_ENABLED: "Turned on two-step verification",
    AuditEventType.TWO_FACTOR_DISABLED: "Turned off two-step verification",
    AuditEventType.TWO_FACTOR_RECOVERY_CODES: "Made new recovery codes",
    AuditEventType.TWO_FACTOR_RESET: "Reset two-step verification",
    AuditEventType.TWO_FACTOR_LOCKED: "Two-step sign-in locked after wrong codes",
    AuditEventType.SESSIONS_ENDED: "Signed out everywhere",
    AuditEventType.REMOTE_INSTALL_REQUESTED: "Requested remote install",
    AuditEventType.REMOTE_INSTALL_DENIED: "Remote install refused",
    AuditEventType.PLAN_AUTO_RESUMED: "Resumed plan after restart",
    AuditEventType.AUTHENTICATION_SUCCESS: "Signed in",
    AuditEventType.AUTHENTICATION_FAILURE: "Sign-in failed",
    AuditEventType.PERMISSION_GRANTED: "Granted permission",
    AuditEventType.PERMISSION_REVOKED: "Revoked permission",
    AuditEventType.POLICY_MATCHED: "Policy matched",
    AuditEventType.AUTHORIZATION_ALLOWED: "Allowed",
    AuditEventType.AUTHORIZATION_DENIED: "Denied",
    AuditEventType.APPROVAL_REQUESTED: "Asked for approval",
    AuditEventType.APPROVAL_GRANTED: "Approved",
    AuditEventType.APPROVAL_REJECTED: "Rejected",
    AuditEventType.PLUGIN_TRUST_CHANGED: "Changed plugin trust",
    AuditEventType.PLUGIN_EXECUTION_BLOCKED: "Blocked plugin run",
    AuditEventType.SCHEDULE_RUN: "Ran automation",
    AuditEventType.SCHEDULE_SKIPPED: "Skipped automation",
    AuditEventType.SCHEDULE_DENIED: "Automation refused",
    AuditEventType.SCHEDULE_FAILED: "Automation failed",
    AuditEventType.SCHEDULE_CONSENT_GRANTED: "Approved automation",
    AuditEventType.SCHEDULE_CONSENT_REVOKED: "Withdrew automation approval",
    AuditEventType.CONSENT_GRANTED: "Remembered approval",
    AuditEventType.CONSENT_REVOKED: "Revoked approval",
    AuditEventType.CONSENT_AUTO_APPROVED: "Ran with remembered approval",
    AuditEventType.CONSENT_APPROVED_ONCE: "Approved once",
    AuditEventType.PREFLIGHT_DECISION: "Checked automation",
    AuditEventType.SECURITY_CONFIGURATION_CHANGED: "Changed security settings",
    AuditEventType.UPDATE_INSTALLED: "Installed update",
    AuditEventType.UPDATE_FAILED: "Update failed",
    AuditEventType.UPDATE_ROLLED_BACK: "Rolled back update",
    AuditEventType.UPDATE_REQUESTED: "Requested update",
}

# Admin actions (AdminService.audit / the admin routes): action -> (label, category).
_ADMIN_ACTIONS: dict[str, tuple[str, AuditCategory]] = {
    "user_create": ("Created user", AuditCategory.USERS),
    "user_update": ("Changed account", AuditCategory.USERS),
    "user_delete": ("Deleted user", AuditCategory.USERS),
    "device_disconnect": ("Disconnected device", AuditCategory.DEVICES),
    "device_delete": ("Deleted device", AuditCategory.DEVICES),
    "user_plugin_enable": ("Enabled plugin", AuditCategory.PLUGINS),
    "user_plugin_disable": ("Disabled plugin", AuditCategory.PLUGINS),
    "user_plugin_delete": ("Removed plugin record", AuditCategory.PLUGINS),
    "settings_update": ("Updated settings", AuditCategory.SETTINGS),
    "settings_reload": ("Reloaded settings", AuditCategory.SETTINGS),
    "credits_set": ("Set credits", AuditCategory.SETTINGS),
    "credits_clear": ("Cleared credits", AuditCategory.SETTINGS),
    "provider_probe": ("Probed provider", AuditCategory.SETTINGS),
    "run_goal": ("Ran a goal", AuditCategory.RUNS),
    "run_dag": ("Ran a test plan", AuditCategory.RUNS),
    "dag_node_kill": ("Stopped a step", AuditCategory.RUNS),
    "action_execute": ("Ran an action as a user", AuditCategory.RUNS),
}
_ADMIN_PREFIX_CATEGORY: tuple[tuple[str, AuditCategory], ...] = (
    ("task_", AuditCategory.RUNS),
    ("test_", AuditCategory.RUNS),
    ("plugin_lab", AuditCategory.PLUGINS),
    ("code_review", AuditCategory.OTHER),
)


class AuditRow(BaseModel):
    """One audit event as the Audit log screen shows it."""

    model_config = ConfigDict(frozen=True)

    id: str
    at: datetime
    type: AuditEventType
    category: AuditCategory
    outcome: AuditOutcome
    routine: bool = Field(description="Per-task bookkeeping, hidden by default")
    actor_id: str | None = None
    actor: str | None = Field(None, description="The actor's e-mail when the account still exists")
    action: str
    target: str | None = None
    target_kind: AuditTargetKind | None = None
    target_id: str | None = Field(None, description="The id the target names (the account, for a per-account change)")
    reason: str | None = None
    plugin_id: str | None = None
    capability: str | None = None
    device_id: str | None = None
    task_id: str | None = None
    details: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class AuditQuery(BaseModel):
    """Filters for the log. Every filter is ANDed; empty = no filter."""

    category: AuditCategory | None = None
    outcome: AuditOutcome | None = None
    type: AuditEventType | None = None
    user: str | None = Field(None, description="An account id: rows it did OR rows about it")
    since: datetime | None = None
    until: datetime | None = None
    q: str | None = Field(None, description="Text to find in the action, target, reason, type or ids")
    routine: bool = Field(False, description="Include per-task bookkeeping (executions, policy matches...)")


class AuditPage(BaseModel):
    """One page of the log, newest first, with what the screen needs to explain it."""

    rows: list[AuditRow]
    matched: int = Field(description="Rows matching the filters")
    offset: int
    limit: int
    kept: int = Field(description="Events held right now (in memory, or in the database when persisted)")
    capacity: int | None = Field(description="Most events held in memory; None when read from the database")
    oldest_at: datetime | None = None
    persisted: bool = Field(False, description="True: read from the database (kept retention_days); False: memory only")
    retention_days: int | None = Field(None, description="Days the database keeps an event (persisted only)")
    counts: dict[AuditCategory, int] = Field(description="Rows per category under every filter but category")


class AuditNames:
    """Display names for ids. Unknown ids stay ids (a deleted account still shows who it was)."""

    def __init__(self, users: Mapping[str, str] | None = None, devices: Mapping[str, str] | None = None) -> None:
        self.users = dict(users or {})
        self.devices = dict(devices or {})

    def user(self, user_id: str | None) -> str | None:
        return self.users.get(user_id) if user_id else None

    def device(self, device_id: str | None) -> str | None:
        return self.devices.get(device_id) if device_id else None


def _outcome(event: AuditEvent) -> AuditOutcome:
    effect = event.effect
    if isinstance(effect, bool):
        return AuditOutcome.ALLOWED if effect else AuditOutcome.DENIED
    if isinstance(effect, str):
        low = effect.lower()
        if low in {"allow", "allowed", "permit", "true"}:
            return AuditOutcome.ALLOWED
        if low in {"deny", "denied", "false", "reject", "rejected"}:
            return AuditOutcome.DENIED
    return AuditOutcome.NONE


def details_of(meta: Mapping[str, Any]) -> dict[str, str | int | float | bool | None]:
    out: dict[str, str | int | float | bool | None] = {}
    for key, value in meta.items():
        if _SECRET_KEY.search(str(key)) or not isinstance(value, _SCALARS):
            continue
        out[str(key)] = value[:_TEXT_MAX] if isinstance(value, str) else value
    return out


def _admin_label(action: str) -> tuple[str, AuditCategory]:
    if action in _ADMIN_ACTIONS:
        return _ADMIN_ACTIONS[action]
    category = next((c for p, c in _ADMIN_PREFIX_CATEGORY if action.startswith(p)), AuditCategory.OTHER)
    return action.replace("_", " ").replace(".", " ").strip().capitalize() or "Admin action", category


def _category(event: AuditEvent, outcome: AuditOutcome) -> AuditCategory:
    if event.event_type in _TYPE_CATEGORY:
        return _TYPE_CATEGORY[event.event_type]
    if event.event_type is AuditEventType.AUTHORIZATION and outcome is AuditOutcome.ALLOWED:
        return AuditCategory.RUNS
    return AuditCategory.ACCESS


def _target(
    event: AuditEvent, meta: Mapping[str, Any], names: AuditNames
) -> tuple[str | None, AuditTargetKind | None, str | None]:
    target_user = meta.get("target_user")
    plugin = meta.get("plugin")
    if isinstance(target_user, str) and target_user:
        who = names.user(target_user) or target_user
        if isinstance(plugin, str) and plugin and plugin != "-":  # a plugin switched for one account
            return f"{plugin} for {who}", AuditTargetKind.PLUGIN, target_user
        return who, AuditTargetKind.USER, target_user
    if event.plugin_id:
        return event.plugin_id, AuditTargetKind.PLUGIN, event.plugin_id
    if isinstance(plugin, str) and plugin and plugin != "-":
        return plugin, AuditTargetKind.PLUGIN, plugin
    device_id = event.device_id or meta.get("device")
    if isinstance(device_id, str) and device_id:
        return names.device(device_id) or device_id, AuditTargetKind.DEVICE, device_id
    setting = meta.get("set")
    if isinstance(setting, str) and setting and setting != "-":
        return setting, AuditTargetKind.SETTING, None
    if event.capability and not event.capability.startswith("admin."):
        return event.capability, AuditTargetKind.CAPABILITY, event.capability
    if event.task_id:
        return event.task_id, AuditTargetKind.TASK, event.task_id
    return None, None, None


def to_row(event: AuditEvent, names: AuditNames) -> AuditRow:
    """One stored event as a screen row."""
    meta = dict(event.metadata or {})
    outcome = _outcome(event)
    if event.event_type is AuditEventType.ADMIN_ACTION:
        name = str(meta.get("action") or (event.capability or "").removeprefix("admin."))
        action, category = _admin_label(name)
        if name == "user_update" and meta.get("changed") == "is_admin":  # the board's "Granted admin access"
            granted = str(meta.get("is_admin")).lower() == "true"
            action = "Granted admin access" if granted else "Removed admin access"
    else:
        action, category = _TYPE_LABEL.get(event.event_type, event.event_type.value), _category(event, outcome)
    target, kind, target_id = _target(event, meta, names)
    actor_id = event.user_id or event.subject
    return AuditRow(
        id=event.event_id,
        at=event.timestamp,
        type=event.event_type,
        category=category,
        outcome=outcome,
        routine=event.event_type in ROUTINE_TYPES
        or (event.event_type is AuditEventType.AUTHORIZATION and outcome is AuditOutcome.ALLOWED),
        actor_id=actor_id,
        actor=names.user(actor_id),
        action=action,
        target=target,
        target_kind=kind,
        target_id=target_id,
        reason=(event.reason or None) and event.reason[:_TEXT_MAX],
        plugin_id=event.plugin_id,
        capability=event.capability,
        device_id=event.device_id,
        task_id=event.task_id,
        details=details_of(meta),
    )


def _aware(value: datetime | None) -> datetime | None:
    """A time without a zone is UTC (the log's own times are UTC)."""
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _matches(row: AuditRow, query: AuditQuery) -> bool:
    """Every filter but the category (the per-category counts are taken here)."""
    if row.routine and not query.routine:
        return False
    if query.outcome is not None and row.outcome is not query.outcome:
        return False
    if query.type is not None and row.type is not query.type:
        return False
    if query.user and query.user not in {row.actor_id, row.target_id}:
        return False
    at, since, until = _aware(row.at), _aware(query.since), _aware(query.until)
    if since is not None and at is not None and at < since:
        return False
    if until is not None and at is not None and at > until:
        return False
    if query.q:
        needle = query.q.strip().lower()
        hay = " ".join(
            str(v)
            for v in (
                row.action,
                row.target,
                row.reason,
                row.type.value,
                row.actor,
                row.actor_id,
                row.capability,
                row.plugin_id,
                row.device_id,
                row.task_id,
            )
            if v
        ).lower()
        if needle not in hay:
            return False
    return True


def query_rows(
    events: Iterable[AuditEvent],
    query: AuditQuery,
    names: AuditNames,
    *,
    offset: int = 0,
    limit: int = 50,
    capacity: int,
) -> AuditPage:
    """Filter, count and page ``events`` (oldest first, as the repository keeps them) newest first."""
    stored = list(events)
    rows = [to_row(e, names) for e in reversed(stored)]
    counts = dict.fromkeys(AuditCategory, 0)
    matched: list[AuditRow] = []
    for row in rows:
        if _matches(row, query):
            counts[row.category] += 1
            if query.category is None or row.category is query.category:
                matched.append(row)
    return AuditPage(
        rows=matched[offset : offset + limit],
        matched=len(matched),
        offset=offset,
        limit=limit,
        kept=len(stored),
        capacity=capacity,
        oldest_at=stored[0].timestamp if stored else None,
        counts=counts,
    )

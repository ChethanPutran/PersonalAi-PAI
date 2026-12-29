"""Audit event model and event types."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from pai.memory.models import utc_now


class AuditEventType(StrEnum):
    """Security-relevant audit event types."""

    AUTHORIZATION = "authorization"
    PLUGIN_ENABLED = "plugin_enabled"
    PLUGIN_DISABLED = "plugin_disabled"
    EXECUTION_STARTED = "execution_started"
    EXECUTION_COMPLETED = "execution_completed"
    EXECUTION_FAILED = "execution_failed"

    DEVICE_REMOTE_ACCESS_CHANGED = "device_remote_access_changed"
    DEVICE_LOG_STREAMING_CHANGED = "device_log_streaming_changed"
    DEVICE_RESOURCE_REPORTING_CHANGED = "device_resource_reporting_changed"
    WATCH_FAILURE_CONTEXT_CHANGED = "watch_failure_context_changed"
    DEVICE_TERMINAL_CHANGED = "device_terminal_changed"
    DEVICE_SIGN_IN_CODE_ISSUED = "device_sign_in_code_issued"
    MANAGED_SERVER_CHANGED = (
        "managed_server_changed"  # a cloud server was created, started, stopped, changed or removed
    )
    TERMINAL_OPENED = "terminal_opened"  # a live terminal was opened (who, which device; never what was typed)
    TERMINAL_CLOSED = "terminal_closed"
    TERMINAL_DENIED = "terminal_denied"
    CHANNEL_OPENED = "channel_opened"  # a live channel was started (who, which device and path; never content)
    CHANNEL_CLOSED = "channel_closed"
    CHANNEL_DENIED = "channel_denied"
    PLUGIN_POLICY_CHANGED = "plugin_policy_changed"  # an admin changed "Enabled for new users" / "Ask before each use"
    INTEGRATION_CHANGED = "integration_changed"  # a user connected, changed or disconnected a service (never a token)
    SKILL_CHANGED = "skill_changed"  # a user created, edited, switched or deleted a skill (never its text)
    SKILL_RUN = "skill_run"  # a run of a skill started or ended
    USAGE_LIMIT_CHANGED = "usage_limit_changed"  # an admin set or cleared an account's monthly LLM limit
    PASSWORD_RESET_CODE_ISSUED = "password_reset_code_issued"  # an admin issued a reset code (never the code)
    TWO_FACTOR_ENABLED = "two_factor_enabled"  # a user turned on two-step verification (never the secret)
    TWO_FACTOR_DISABLED = "two_factor_disabled"  # a user turned it off
    TWO_FACTOR_RECOVERY_CODES = "two_factor_recovery_codes"  # a user made new recovery codes (never the codes)
    TWO_FACTOR_RESET = "two_factor_reset"  # an admin turned it off for an account that lost its authenticator
    TWO_FACTOR_LOCKED = "two_factor_locked"  # too many wrong two-step codes at sign-in: the code step is locked
    SESSIONS_ENDED = "sessions_ended"  # a user signed out everywhere (every login token ended)
    REMOTE_INSTALL_REQUESTED = "remote_install_requested"
    REMOTE_INSTALL_DENIED = "remote_install_denied"
    PLAN_AUTO_RESUMED = "plan_auto_resumed"  # the server resumed an interrupted plan by itself after a restart

    AUTHENTICATION_SUCCESS = "authentication_success"
    AUTHENTICATION_FAILURE = "authentication_failure"

    PERMISSION_GRANTED = "permission_granted"
    PERMISSION_REVOKED = "permission_revoked"

    POLICY_MATCHED = "policy_matched"
    AUTHORIZATION_ALLOWED = "authorization_allowed"
    AUTHORIZATION_DENIED = "authorization_denied"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_GRANTED = "approval_granted"
    APPROVAL_REJECTED = "approval_rejected"

    PLUGIN_TRUST_CHANGED = "plugin_trust_changed"
    PLUGIN_EXECUTION_BLOCKED = "plugin_execution_blocked"

    SCHEDULE_RUN = "schedule_run"
    SCHEDULE_SKIPPED = "schedule_skipped"
    SCHEDULE_DENIED = "schedule_denied"
    SCHEDULE_FAILED = "schedule_failed"
    SCHEDULE_CONSENT_GRANTED = "schedule_consent_granted"
    SCHEDULE_CONSENT_REVOKED = "schedule_consent_revoked"

    CONSENT_GRANTED = "consent_granted"  # a session/always grant was created
    CONSENT_REVOKED = "consent_revoked"
    CONSENT_AUTO_APPROVED = "consent_auto_approved"  # a run proceeded without a prompt (grant / admin)
    CONSENT_APPROVED_ONCE = "consent_approved_once"
    PREFLIGHT_DECISION = "preflight_decision"

    SECURITY_CONFIGURATION_CHANGED = "security_configuration_changed"
    ADMIN_ACTION = "admin_action"

    UPDATE_INSTALLED = "update_installed"
    UPDATE_FAILED = "update_failed"
    UPDATE_ROLLED_BACK = "update_rolled_back"
    UPDATE_REQUESTED = "update_requested"  # an admin asked for a check / install / rollback


@dataclass(frozen=True)
class AuditEvent:
    """A single security audit event."""

    event_id: str
    event_type: AuditEventType
    subject: str | None
    action: str | None
    permission: str | None
    resource: str | None
    request_id: str
    effect: str | bool | None
    reason: str | None
    risk_level: str | None
    policies: list[str]
    user_id: str | None
    plugin_id: str | None
    capability: str | None
    device_id: str | None = None
    task_id: str | None = None
    timestamp: datetime = field(default_factory=utc_now)
    metadata: Mapping[str, Any] = field(default_factory=dict)

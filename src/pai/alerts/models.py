"""Data shapes of admin alerts (design PAI-OBS-010): the signals a check reads, what a rule finds, and what the admin
routes return."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from pai.config.models.alerts import AlertRuleName, AlertSeverity, ThresholdUnit


class AlertState(StrEnum):
    FIRING = "firing"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


OPEN_STATES = (AlertState.FIRING, AlertState.ACKNOWLEDGED)


class AlertSubject(StrEnum):
    """What an alert is about."""

    DEVICE = "device"
    PROVIDER = "provider"
    SERVER = "server"  # this PAI server as a whole (request failures)
    USER = "user"
    DATABASE = "database"
    CLOUD_SERVER = "cloud_server"
    LLM_ROUTE = "llm_route"


class ResolvedBy(StrEnum):
    """Who closed an alert, when it was not an admin (an admin's id is stored otherwise)."""

    AUTO = "auto"  # the condition cleared
    RULE_OFF = "rule_off"  # the rule was switched off


class AlertChange(StrEnum):
    """Why an ``alert.changed`` event was published."""

    FIRED = "fired"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


# ---------------------------------------------------------------- signals (what one check reads)


class DeviceSignal(BaseModel):
    id: str
    name: str
    online: bool
    last_seen: datetime | None = None


class ProviderSignal(BaseModel):
    family: str
    provider: str
    in_use: bool
    circuit_open: bool
    last_failure: str | None = None


class RequestWindow(BaseModel):
    total: int = 0
    failed: int = 0
    window_minutes: int = 0


class UsageSignal(BaseModel):
    user_id: str
    label: str
    percent: float | None = None  # None: no limit


class DatabaseSignal(BaseModel):
    ok: bool
    latency_ms: float | None = None
    error: str | None = None


class ResourceSignal(BaseModel):
    device_id: str
    name: str
    disk_pct: float | None = None
    memory_pct: float | None = None


class CloudServerSignal(BaseModel):
    id: str
    label: str
    used_hours: float
    limit_hours: float | None = None


class LLMRouteSignal(BaseModel):
    route: str
    provider: str
    model: str
    consecutive_failures: int = 0
    last_error: str = ""


class Signals(BaseModel):
    """Everything one check read. ``None`` = that signal could not be read this time: its rule is skipped and its open
    alerts stay as they are (a missing signal never resolves anything)."""

    devices: list[DeviceSignal] | None = None
    providers: list[ProviderSignal] | None = None
    requests: RequestWindow | None = None
    usage: list[UsageSignal] | None = None
    database: DatabaseSignal | None = None
    resources: list[ResourceSignal] | None = None
    cloud_servers: list[CloudServerSignal] | None = None
    llm_routes: list[LLMRouteSignal] | None = None


class Finding(BaseModel):
    """A rule's condition holds for one subject right now."""

    rule: AlertRuleName
    subject_type: AlertSubject
    subject_id: str
    subject_label: str = ""
    title: str
    detail: str = ""
    can_open: bool = True  # False: keeps an open alert open but never opens a new one


# ---------------------------------------------------------------- API views


class AlertView(BaseModel):
    id: str
    rule: AlertRuleName
    severity: AlertSeverity
    state: AlertState
    subject_type: AlertSubject
    subject_id: str
    subject_label: str
    title: str
    detail: str
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_at: datetime | None = None
    acknowledged_by: str | None = None
    resolved_at: datetime | None = None
    resolved_by: str | None = None


class AlertPage(BaseModel):
    """Newest first; ``next_before`` asks for the next (older) page."""

    items: list[AlertView]
    firing: int
    acknowledged: int
    next_before: datetime | None = None


class RuleView(BaseModel):
    rule: AlertRuleName
    name: str
    description: str
    unit: ThresholdUnit
    enabled: bool
    threshold: float
    severity: AlertSeverity
    notify: bool
    open: int = 0
    skipped: bool = False  # its signal could not be read at the last check


class RulesOut(BaseModel):
    enabled: bool
    check_interval_seconds: int
    last_check_at: datetime | None = None
    rules: list[RuleView]


class RuleUpdate(BaseModel):
    """Change one rule. Unset fields stay as they are."""

    enabled: bool | None = None
    threshold: float | None = Field(default=None, ge=0, le=1_000_000)
    severity: AlertSeverity | None = None
    notify: bool | None = None


class CheckReport(BaseModel):
    """What one check did."""

    checked_at: datetime
    fired: int = 0
    resolved: int = 0
    still_open: int = 0
    skipped: list[AlertRuleName] = Field(default_factory=list)

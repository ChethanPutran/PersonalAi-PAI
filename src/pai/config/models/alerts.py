"""Settings for admin alerts (the ``alerts:`` section; design PAI-OBS-010).

A fixed set of rules (``AlertRuleName``) is checked by the server every ``check_interval_seconds`` over signals it
already has: device presence, provider circuits, request outcomes, usage against limits, the database, device resource
reports, cloud-server hours and model routes whose calls keep failing. Each rule has a switch, a threshold (its unit is the rule's own: minutes, percent or
milliseconds, see ``RULE_UNITS``), a severity and whether admins get an entry in their notification feed.
"""

from enum import StrEnum

from pydantic import BaseModel, Field

DEFAULT_CHECK_INTERVAL_SECONDS = 60
DEFAULT_RETENTION_DAYS = 90
DEFAULT_MAX_ALERTS = 5000
DEFAULT_DEVICE_OFFLINE_LOOKBACK_HOURS = 168
DEFAULT_REQUEST_WINDOW_MINUTES = 15
DEFAULT_REQUEST_MIN_COUNT = 5


class AlertRuleName(StrEnum):
    """The rules the server knows. New rules are code: an admin cannot write one."""

    DEVICE_OFFLINE = "device_offline"
    PROVIDER_FAILING = "provider_failing"
    REQUEST_FAILURES = "request_failures"
    USAGE_NEAR_LIMIT = "usage_near_limit"
    DATABASE_UNHEALTHY = "database_unhealthy"
    DEVICE_RESOURCES_HIGH = "device_resources_high"
    SERVER_QUOTA = "server_quota"
    LLM_ROUTE_FAILING = "llm_route_failing"


class AlertSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class ThresholdUnit(StrEnum):
    MINUTES = "minutes"
    PERCENT = "percent"
    MILLISECONDS = "ms"
    CALLS = "calls"  # calls in a row
    NONE = "none"  # the rule has no number (it fires on a state, e.g. an open circuit)


#: what each rule's ``threshold`` is measured in (the admin view shows the unit next to the number)
RULE_UNITS: dict[AlertRuleName, ThresholdUnit] = {
    AlertRuleName.DEVICE_OFFLINE: ThresholdUnit.MINUTES,
    AlertRuleName.PROVIDER_FAILING: ThresholdUnit.NONE,
    AlertRuleName.REQUEST_FAILURES: ThresholdUnit.PERCENT,
    AlertRuleName.USAGE_NEAR_LIMIT: ThresholdUnit.PERCENT,
    AlertRuleName.DATABASE_UNHEALTHY: ThresholdUnit.MILLISECONDS,
    AlertRuleName.DEVICE_RESOURCES_HIGH: ThresholdUnit.PERCENT,
    AlertRuleName.SERVER_QUOTA: ThresholdUnit.PERCENT,
    AlertRuleName.LLM_ROUTE_FAILING: ThresholdUnit.CALLS,
}


class AlertRuleConfig(BaseModel):
    """One rule's settings."""

    enabled: bool = True
    threshold: float = Field(default=0, ge=0, le=1_000_000)
    severity: AlertSeverity = AlertSeverity.WARNING
    notify: bool = True  # also put an entry in every admin's notification feed (the app's bell)


class AlertRulesConfig(BaseModel):
    """Every rule, with its own default threshold."""

    device_offline: AlertRuleConfig = Field(default_factory=lambda: AlertRuleConfig(threshold=10))
    provider_failing: AlertRuleConfig = Field(default_factory=AlertRuleConfig)
    request_failures: AlertRuleConfig = Field(
        default_factory=lambda: AlertRuleConfig(threshold=50, severity=AlertSeverity.CRITICAL)
    )
    usage_near_limit: AlertRuleConfig = Field(
        default_factory=lambda: AlertRuleConfig(threshold=80, severity=AlertSeverity.INFO)
    )
    database_unhealthy: AlertRuleConfig = Field(
        default_factory=lambda: AlertRuleConfig(threshold=500, severity=AlertSeverity.CRITICAL)
    )
    device_resources_high: AlertRuleConfig = Field(default_factory=lambda: AlertRuleConfig(threshold=90))
    server_quota: AlertRuleConfig = Field(default_factory=lambda: AlertRuleConfig(threshold=100))
    # every call of a model route failed N times in a row (a retired model, a refused key): replies quietly degrade
    llm_route_failing: AlertRuleConfig = Field(
        default_factory=lambda: AlertRuleConfig(threshold=3, severity=AlertSeverity.CRITICAL)
    )

    def get(self, rule: AlertRuleName) -> AlertRuleConfig:
        value: AlertRuleConfig = getattr(self, rule.value)
        return value


class AlertsConfig(BaseModel):
    """How often rules are checked, how long alerts are kept and each rule's settings. Reloadable."""

    enabled: bool = True  # off: nothing is checked and the admin routes answer 404
    check_interval_seconds: int = Field(default=DEFAULT_CHECK_INTERVAL_SECONDS, ge=10, le=3600)
    retention_days: int = Field(default=DEFAULT_RETENTION_DAYS, ge=1, le=3650)  # resolved alerts older are deleted
    max_alerts: int = Field(default=DEFAULT_MAX_ALERTS, ge=100, le=1_000_000)
    # A device offline longer than this is old news: no NEW alert is opened for it (an open one stays open).
    device_offline_lookback_hours: int = Field(default=DEFAULT_DEVICE_OFFLINE_LOOKBACK_HOURS, ge=1, le=24 * 365)
    request_failures_window_minutes: int = Field(default=DEFAULT_REQUEST_WINDOW_MINUTES, ge=1, le=24 * 60)
    request_failures_min_count: int = Field(default=DEFAULT_REQUEST_MIN_COUNT, ge=1, le=10_000)
    rules: AlertRulesConfig = Field(default_factory=AlertRulesConfig)

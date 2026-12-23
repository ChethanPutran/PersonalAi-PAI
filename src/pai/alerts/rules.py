"""The alert rules: pure functions from one check's ``Signals`` to ``Finding``s (design PAI-OBS-010).

Each rule returns ``None`` when its signal is missing (skipped: open alerts stay as they are) or the list of subjects for
which its condition holds now. No model is ever asked; every title is a fixed phrase with names the server already
holds (device names, provider ids, e-mails).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pai.alerts.models import AlertSubject, Finding, Signals
from pai.config.models.alerts import AlertRuleConfig, AlertRuleName, AlertsConfig

#: the name the admin view shows for each rule
RULE_NAMES: dict[AlertRuleName, str] = {
    AlertRuleName.DEVICE_OFFLINE: "Device offline",
    AlertRuleName.PROVIDER_FAILING: "Provider failing",
    AlertRuleName.REQUEST_FAILURES: "Requests failing",
    AlertRuleName.USAGE_NEAR_LIMIT: "User near limit",
    AlertRuleName.DATABASE_UNHEALTHY: "Database",
    AlertRuleName.DEVICE_RESOURCES_HIGH: "Device resources",
    AlertRuleName.SERVER_QUOTA: "Cloud server hours",
    AlertRuleName.LLM_ROUTE_FAILING: "Model route failing",
}

#: title of the feed entry sent when an alert clears by itself (``{label}`` = the subject's name)
RESOLVED_TITLES: dict[AlertRuleName, str] = {
    AlertRuleName.DEVICE_OFFLINE: "Device {label} came back online",
    AlertRuleName.PROVIDER_FAILING: "{label} is answering again",
    AlertRuleName.REQUEST_FAILURES: "Requests are succeeding again",
    AlertRuleName.USAGE_NEAR_LIMIT: "{label} is back under the usage alert level",
    AlertRuleName.DATABASE_UNHEALTHY: "The database is healthy again",
    AlertRuleName.DEVICE_RESOURCES_HIGH: "{label} is back under the resource alert level",
    AlertRuleName.SERVER_QUOTA: "{label} is back under its hours alert level",
    AlertRuleName.LLM_ROUTE_FAILING: "Model route {label} is answering again",
}


def _fmt(value: float) -> str:
    return f"{value:g}"


def describe(rule: AlertRuleName, cfg: AlertRuleConfig, alerts: AlertsConfig) -> str:
    """One line saying when the rule fires, with its current numbers."""
    t = _fmt(cfg.threshold)
    texts = {
        AlertRuleName.DEVICE_OFFLINE: f"A paired device has been offline for {t} minutes",
        AlertRuleName.PROVIDER_FAILING: "A web search or maps provider in use stops answering (its circuit opens)",
        AlertRuleName.REQUEST_FAILURES: (
            f"{t}% of requests fail within {alerts.request_failures_window_minutes} minutes "
            f"(at least {alerts.request_failures_min_count} requests)"
        ),
        AlertRuleName.USAGE_NEAR_LIMIT: f"A user reaches {t}% of their monthly limit",
        AlertRuleName.DATABASE_UNHEALTHY: f"The database is unreachable or answers slower than {t} ms",
        AlertRuleName.DEVICE_RESOURCES_HIGH: f"A device's disk or memory is more than {t}% full",
        AlertRuleName.SERVER_QUOTA: f"A cloud server has used {t}% of its monthly hours",
        AlertRuleName.LLM_ROUTE_FAILING: f"{t} calls in a row to a model route fail (a retired model, a refused key)",
    }
    return texts[rule]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def device_offline(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """Offline for ``threshold`` minutes. A device offline longer than ``device_offline_lookback_hours`` keeps an open
    alert open but never opens a new one (an old, unused device is not news)."""
    if s.devices is None:
        return None
    out = []
    for d in s.devices:
        if d.online or d.last_seen is None:
            continue
        gone = now - _aware(d.last_seen)
        if gone < timedelta(minutes=cfg.threshold):
            continue
        minutes = int(gone.total_seconds() // 60)
        out.append(
            Finding(
                rule=AlertRuleName.DEVICE_OFFLINE,
                subject_type=AlertSubject.DEVICE,
                subject_id=d.id,
                subject_label=d.name,
                title=f"Device {d.name} went offline",
                detail=f"Offline for {minutes} minutes",
                can_open=gone <= timedelta(hours=alerts.device_offline_lookback_hours),
            )
        )
    return out


def provider_failing(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """A provider the family uses has its circuit open (repeated failures, a 429 or a refused key)."""
    if s.providers is None:
        return None
    return [
        Finding(
            rule=AlertRuleName.PROVIDER_FAILING,
            subject_type=AlertSubject.PROVIDER,
            subject_id=f"{p.family}:{p.provider}",
            subject_label=f"{p.provider} ({p.family.replace('_', ' ')})",
            title=f"{p.provider} ({p.family.replace('_', ' ')}) stopped answering",
            detail=f"Last failure: {p.last_failure}" if p.last_failure else "Its circuit is open",
        )
        for p in s.providers
        if p.in_use and p.circuit_open
    ]


def request_failures(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """The share of failed requests in the window reaches ``threshold`` percent (with enough requests to mean it)."""
    if s.requests is None:
        return None
    w = s.requests
    if w.total < alerts.request_failures_min_count or w.total == 0:
        return []
    pct = 100.0 * w.failed / w.total
    if pct < cfg.threshold:
        return []
    return [
        Finding(
            rule=AlertRuleName.REQUEST_FAILURES,
            subject_type=AlertSubject.SERVER,
            subject_id="requests",
            subject_label="Requests",
            title=f"{round(pct)}% of requests failed",
            detail=f"{w.failed} of {w.total} requests in the last {w.window_minutes} minutes",
        )
    ]


def usage_near_limit(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """A user with a monthly limit has used ``threshold`` percent of it."""
    if s.usage is None:
        return None
    return [
        Finding(
            rule=AlertRuleName.USAGE_NEAR_LIMIT,
            subject_type=AlertSubject.USER,
            subject_id=u.user_id,
            subject_label=u.label,
            title=f"{u.label} reached {_fmt(cfg.threshold)}% of the monthly limit",
            detail=f"{_fmt(u.percent)}% used",
        )
        for u in s.usage
        if u.percent is not None and u.percent >= cfg.threshold
    ]


def database_unhealthy(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """The main database does not answer, or its round trip is slower than ``threshold`` ms."""
    if s.database is None:
        return None
    db = s.database
    if db.ok and (db.latency_ms is None or db.latency_ms <= cfg.threshold):
        return []
    title = "The database is not answering" if not db.ok else "The database is slow"
    detail = (db.error or "No answer")[:200] if not db.ok else f"Round trip {_fmt(db.latency_ms or 0)} ms"
    return [
        Finding(
            rule=AlertRuleName.DATABASE_UNHEALTHY,
            subject_type=AlertSubject.DATABASE,
            subject_id="main",
            subject_label="Database",
            title=title,
            detail=detail,
        )
    ]


def device_resources_high(
    s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime
) -> list[Finding] | None:
    """A device's latest (fresh) report says its disk or memory is fuller than ``threshold`` percent."""
    if s.resources is None:
        return None
    out = []
    for r in s.resources:
        parts = [
            f"{label} {_fmt(v)}% full"
            for label, v in (("disk", r.disk_pct), ("memory", r.memory_pct))
            if v is not None and v > cfg.threshold
        ]
        if parts:
            out.append(
                Finding(
                    rule=AlertRuleName.DEVICE_RESOURCES_HIGH,
                    subject_type=AlertSubject.DEVICE,
                    subject_id=r.device_id,
                    subject_label=r.name,
                    title=f"{r.name} is running out of space or memory",
                    detail=", ".join(parts).capitalize(),
                )
            )
    return out


def server_quota(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """A cloud server with an hours limit has used ``threshold`` percent of it this month."""
    if s.cloud_servers is None:
        return None
    out = []
    for c in s.cloud_servers:
        if not c.limit_hours:
            continue
        pct = 100.0 * c.used_hours / c.limit_hours
        if pct >= cfg.threshold:
            out.append(
                Finding(
                    rule=AlertRuleName.SERVER_QUOTA,
                    subject_type=AlertSubject.CLOUD_SERVER,
                    subject_id=c.id,
                    subject_label=c.label,
                    title=f"{c.label} used {round(pct)}% of its monthly hours",
                    detail=f"{_fmt(round(c.used_hours, 1))} of {_fmt(c.limit_hours)} hours",
                )
            )
    return out


def llm_route_failing(s: Signals, cfg: AlertRuleConfig, alerts: AlertsConfig, now: datetime) -> list[Finding] | None:
    """The last ``threshold`` calls of a model route (on its current provider and model) all failed."""
    if s.llm_routes is None:
        return None
    need = max(1, int(cfg.threshold))
    return [
        Finding(
            rule=AlertRuleName.LLM_ROUTE_FAILING,
            subject_type=AlertSubject.LLM_ROUTE,
            subject_id=r.route,
            subject_label=r.route,
            title=f"Model route {r.route} is failing",
            detail=(
                f"{r.model} on {r.provider}: the last {r.consecutive_failures} calls failed. Last error: "
                f"{r.last_error or 'unknown'}"
            )[:400],
        )
        for r in s.llm_routes
        if r.consecutive_failures >= need
    ]


RuleFn = Callable[[Signals, AlertRuleConfig, AlertsConfig, datetime], "list[Finding] | None"]

RULES: dict[AlertRuleName, RuleFn] = {
    AlertRuleName.DEVICE_OFFLINE: device_offline,
    AlertRuleName.PROVIDER_FAILING: provider_failing,
    AlertRuleName.REQUEST_FAILURES: request_failures,
    AlertRuleName.USAGE_NEAR_LIMIT: usage_near_limit,
    AlertRuleName.DATABASE_UNHEALTHY: database_unhealthy,
    AlertRuleName.DEVICE_RESOURCES_HIGH: device_resources_high,
    AlertRuleName.SERVER_QUOTA: server_quota,
    AlertRuleName.LLM_ROUTE_FAILING: llm_route_failing,
}

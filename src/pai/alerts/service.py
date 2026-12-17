"""Admin alerts: checks the rules, keeps one open alert per rule and subject, tells admins (design PAI-OBS-010).

Every ``alerts.check_interval_seconds`` the service reads the signals (``ContextSignals``) and runs each enabled rule
(``pai.alerts.rules``). For every subject a rule finds, an OPEN alert (firing or acknowledged) is kept: created when
missing (``fired``: an entry in every admin's notification feed when the rule's ``notify`` is on, and an
``alert.changed`` event for the admin panel), refreshed when present. An open alert whose subject the rule no longer
finds is resolved by the server (``resolved_by: auto``, with a "came back" feed entry); a rule switched off resolves
its open alerts (``rule_off``). A rule whose signal could not be read is skipped and changes nothing. Admins can
acknowledge (stays open, no more news) or resolve (if the condition still holds, the next check opens a new alert).

Request outcomes are counted here from ``dag.completed`` / ``dag.failed`` events, in memory, over the rule's window.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import uuid4

from loguru import logger
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.alerts.models import (
    OPEN_STATES,
    AlertChange,
    AlertPage,
    AlertState,
    AlertSubject,
    AlertView,
    CheckReport,
    Finding,
    RequestWindow,
    ResolvedBy,
    RulesOut,
    RuleUpdate,
    RuleView,
    Signals,
)
from pai.alerts.rules import RESOLVED_TITLES, RULE_NAMES, RULES, describe
from pai.config.models.alerts import RULE_UNITS, AlertRuleName, AlertsConfig, AlertSeverity
from pai.event_bus.bus import EventBus
from pai.event_bus.events import Event, EventType
from pai.notifications.feed import NewNotification, NotificationKind, NotificationLevel, SubjectType
from pai.storage.models import AlertModel, UserModel

MAX_PAGE = 200
MAX_TITLE_CHARS = 200
MAX_DETAIL_CHARS = 400
MAX_REQUEST_SAMPLES = 100_000

LEVEL_OF: dict[AlertSeverity, NotificationLevel] = {
    AlertSeverity.INFO: NotificationLevel.INFO,
    AlertSeverity.WARNING: NotificationLevel.ATTENTION,
    AlertSeverity.CRITICAL: NotificationLevel.ERROR,
}


class AlertNotFoundError(KeyError):
    """No alert with that id."""


class SignalReader(Protocol):
    async def read(self) -> Signals: ...


class Feed(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def record(self, entry: NewNotification, *, replace_request: bool = False) -> Any: ...


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _view(row: AlertModel) -> AlertView:
    return AlertView(
        id=row.id,
        rule=AlertRuleName(row.rule),
        severity=AlertSeverity(row.severity),
        state=AlertState(row.state),
        subject_type=AlertSubject(row.subject_type),
        subject_id=row.subject_id,
        subject_label=row.subject_label or "",
        title=row.title,
        detail=row.detail or "",
        first_seen_at=_utc(row.first_seen_at),
        last_seen_at=_utc(row.last_seen_at),
        acknowledged_at=_utc(row.acknowledged_at) if row.acknowledged_at else None,
        acknowledged_by=row.acknowledged_by,
        resolved_at=_utc(row.resolved_at) if row.resolved_at else None,
        resolved_by=row.resolved_by,
    )


class AlertService:
    """Checks the alert rules on a timer and keeps the alert history."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        config: AlertsConfig | None = None,
        signals: SignalReader,
        feed: Feed | None = None,
        event_bus: EventBus | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_factory
        self.config = config or AlertsConfig()
        self._signals = signals
        self._feed = feed
        self._bus = event_bus
        self._now = clock or (lambda: datetime.now(UTC))
        self._requests: deque[tuple[datetime, bool]] = deque(maxlen=MAX_REQUEST_SAMPLES)
        self._subs: list[str] = []
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.last_check: CheckReport | None = None

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._bus is not None:
            for event_type in (EventType.DAG_COMPLETED, EventType.DAG_FAILED):
                self._subs.append(await self._bus.subscribe(event_type.value, self._on_dag_finished))
        self._task = asyncio.create_task(self._loop(), name="alerts")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for sub_id in self._subs:
            try:
                if self._bus is not None:
                    await self._bus.unsubscribe(sub_id)
            except Exception as exc:  # noqa: BLE001 - shutdown: keep unsubscribing the rest
                logger.debug("alerts: unsubscribe {} failed: {}", sub_id, exc)
        self._subs.clear()

    def apply_config(self, config: AlertsConfig) -> None:
        """Swap in new settings (a reload or a rule change); the next check uses them."""
        self.config = config

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.config.check_interval_seconds)
            if not self.enabled:
                continue
            try:
                await self.check()
                await self.prune()
            except Exception as exc:  # noqa: BLE001 - the loop must survive a bad round
                logger.warning("alerts: check failed: {}", exc)

    # ------------------------------------------------------------------ request outcomes
    async def _on_dag_finished(self, event: Event) -> None:
        name = getattr(event.event_type, "value", str(event.event_type))
        data = event.data or {}
        failed = name == EventType.DAG_FAILED.value or int(data.get("failed") or 0) > 0
        self.record_request(failed)

    def record_request(self, failed: bool) -> None:
        self._requests.append((self._now(), failed))

    def request_window(self) -> RequestWindow:
        minutes = self.config.request_failures_window_minutes
        cutoff = self._now() - timedelta(minutes=minutes)
        while self._requests and self._requests[0][0] < cutoff:
            self._requests.popleft()
        return RequestWindow(
            total=len(self._requests), failed=sum(1 for _, f in self._requests if f), window_minutes=minutes
        )

    # ------------------------------------------------------------------ checking
    async def check(self) -> CheckReport:
        """Run every rule once and reconcile the open alerts with what they found."""
        async with self._lock:
            now = self._now()
            signals = await self._signals.read()
            signals.requests = self.request_window()
            report = CheckReport(checked_at=now)
            for rule in AlertRuleName:
                cfg = self.config.rules.get(rule)
                if not cfg.enabled:
                    _, resolved, _ = await self._reconcile(rule, [], now, resolved_by=ResolvedBy.RULE_OFF)
                    report.resolved += resolved
                    continue
                findings = RULES[rule](signals, cfg, self.config, now)
                if findings is None:
                    report.skipped.append(rule)
                    continue
                fired, resolved, kept = await self._reconcile(rule, findings, now)
                report.fired += fired
                report.resolved += resolved
                report.still_open += kept
            self.last_check = report
            return report

    async def _reconcile(
        self, rule: AlertRuleName, findings: list[Finding], now: datetime, *, resolved_by: ResolvedBy | None = None
    ) -> tuple[int, int, int]:
        """Open, refresh and resolve this rule's alerts. Returns how many fired, were resolved and are still open."""
        cfg = self.config.rules.get(rule)
        by_subject = {(f.subject_type.value, f.subject_id): f for f in findings}
        fired: list[AlertView] = []
        resolved: list[AlertView] = []
        kept = 0
        async with self._sessions() as session:
            open_rows = (
                (
                    await session.execute(
                        select(AlertModel).where(
                            AlertModel.rule == rule.value, AlertModel.state.in_([s.value for s in OPEN_STATES])
                        )
                    )
                )
                .scalars()
                .all()
            )
            open_by_subject = {(r.subject_type, r.subject_id): r for r in open_rows}
            for key, row in open_by_subject.items():
                finding = by_subject.get(key)
                if finding is None:
                    row.state = AlertState.RESOLVED.value
                    row.resolved_at = now
                    row.resolved_by = (resolved_by or ResolvedBy.AUTO).value
                    resolved.append(_view(row))
                    continue
                row.last_seen_at = now
                row.title = _one_line(finding.title, MAX_TITLE_CHARS)
                row.detail = _one_line(finding.detail, MAX_DETAIL_CHARS)
                kept += 1
            for key, finding in by_subject.items():
                if key in open_by_subject or not finding.can_open:
                    continue
                row = AlertModel(
                    id=uuid4().hex,
                    rule=rule.value,
                    severity=cfg.severity.value,
                    state=AlertState.FIRING.value,
                    subject_type=finding.subject_type.value,
                    subject_id=finding.subject_id,
                    subject_label=_one_line(finding.subject_label, MAX_TITLE_CHARS),
                    title=_one_line(finding.title, MAX_TITLE_CHARS),
                    detail=_one_line(finding.detail, MAX_DETAIL_CHARS),
                    first_seen_at=now,
                    last_seen_at=now,
                )
                session.add(row)
                await session.flush()
                fired.append(_view(row))
            await session.commit()
        for view in fired:
            await self._announce(view, AlertChange.FIRED, notify=cfg.notify)
        for view in resolved:
            await self._announce(
                view, AlertChange.RESOLVED, notify=cfg.notify and resolved_by is None and view.subject_label != ""
            )
        return len(fired), len(resolved), kept

    # ------------------------------------------------------------------ admin actions
    async def page(
        self,
        *,
        state: AlertState | None = None,
        open_only: bool = False,
        rule: AlertRuleName | None = None,
        severity: AlertSeverity | None = None,
        limit: int = 50,
        before: datetime | None = None,
    ) -> AlertPage:
        limit = max(1, min(limit, MAX_PAGE))
        async with self._sessions() as session:
            q = select(AlertModel)
            if open_only:
                q = q.where(AlertModel.state.in_([s.value for s in OPEN_STATES]))
            elif state is not None:
                q = q.where(AlertModel.state == state.value)
            if rule is not None:
                q = q.where(AlertModel.rule == rule.value)
            if severity is not None:
                q = q.where(AlertModel.severity == severity.value)
            if before is not None:
                q = q.where(AlertModel.last_seen_at < before)
            rows = (await session.execute(q.order_by(AlertModel.last_seen_at.desc()).limit(limit + 1))).scalars().all()
            counts = await self._counts(session)
        items = [_view(r) for r in rows[:limit]]
        more = len(rows) > limit
        return AlertPage(
            items=items,
            firing=counts.get(AlertState.FIRING.value, 0),
            acknowledged=counts.get(AlertState.ACKNOWLEDGED.value, 0),
            next_before=items[-1].last_seen_at if more and items else None,
        )

    async def acknowledge(self, alert_id: str, admin_id: str) -> AlertView:
        """Firing -> acknowledged (still open: the server keeps refreshing it and resolves it when it clears)."""
        async with self._sessions() as session:
            row = await self._get(session, alert_id)
            if row.state == AlertState.FIRING.value:
                row.state = AlertState.ACKNOWLEDGED.value
                row.acknowledged_at, row.acknowledged_by = self._now(), admin_id
                view = _view(row)
                await session.commit()
                await self._announce(view, AlertChange.ACKNOWLEDGED, notify=False)
                return view
            return _view(row)

    async def resolve(self, alert_id: str, admin_id: str) -> AlertView:
        """Close an open alert by hand. If the condition still holds, the next check opens a new one."""
        async with self._sessions() as session:
            row = await self._get(session, alert_id)
            if row.state != AlertState.RESOLVED.value:
                row.state = AlertState.RESOLVED.value
                row.resolved_at, row.resolved_by = self._now(), admin_id
                view = _view(row)
                await session.commit()
                await self._announce(view, AlertChange.RESOLVED, notify=False)
                return view
            return _view(row)

    async def rules(self) -> RulesOut:
        """Every rule with its settings, a one-line description and how many alerts it has open."""
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(AlertModel.rule, func.count())
                    .where(AlertModel.state.in_([s.value for s in OPEN_STATES]))
                    .group_by(AlertModel.rule)
                )
            ).all()
            open_counts = {str(rule_name): int(n) for rule_name, n in rows}
        skipped = set(self.last_check.skipped) if self.last_check else set()
        views = []
        for rule in AlertRuleName:
            cfg = self.config.rules.get(rule)
            views.append(
                RuleView(
                    rule=rule,
                    name=RULE_NAMES[rule],
                    description=describe(rule, cfg, self.config),
                    unit=RULE_UNITS[rule],
                    enabled=cfg.enabled,
                    threshold=cfg.threshold,
                    severity=cfg.severity,
                    notify=cfg.notify,
                    open=int(open_counts.get(rule.value, 0)),
                    skipped=cfg.enabled and rule in skipped,
                )
            )
        return RulesOut(
            enabled=self.enabled,
            check_interval_seconds=self.config.check_interval_seconds,
            last_check_at=self.last_check.checked_at if self.last_check else None,
            rules=views,
        )

    def updated_config(self, rule: AlertRuleName, change: RuleUpdate) -> AlertsConfig:
        """The settings with ``change`` applied to ``rule`` (validated; not applied yet)."""
        cfg = self.config.rules.get(rule).model_copy(update=change.model_dump(exclude_none=True))
        rules = self.config.rules.model_copy(update={rule.value: cfg})
        return AlertsConfig.model_validate({**self.config.model_dump(), "rules": rules.model_dump()})

    async def prune(self) -> int:
        """Delete resolved alerts past the retention time, then the oldest resolved beyond ``max_alerts``."""
        cutoff = self._now() - timedelta(days=self.config.retention_days)
        async with self._sessions() as session:
            result = await session.execute(
                delete(AlertModel).where(
                    AlertModel.state == AlertState.RESOLVED.value, AlertModel.last_seen_at < cutoff
                )
            )
            removed = int(getattr(result, "rowcount", 0) or 0)
            total = int((await session.execute(select(func.count()).select_from(AlertModel))).scalar_one())
            extra = total - self.config.max_alerts
            if extra > 0:
                oldest = (
                    (
                        await session.execute(
                            select(AlertModel.id)
                            .where(AlertModel.state == AlertState.RESOLVED.value)
                            .order_by(AlertModel.last_seen_at)
                            .limit(extra)
                        )
                    )
                    .scalars()
                    .all()
                )
                if oldest:
                    await session.execute(delete(AlertModel).where(AlertModel.id.in_(list(oldest))))
                    removed += len(oldest)
            await session.commit()
        return removed

    # ------------------------------------------------------------------ helpers
    @staticmethod
    async def _get(session: AsyncSession, alert_id: str) -> AlertModel:
        row = await session.get(AlertModel, alert_id)
        if row is None:
            raise AlertNotFoundError(alert_id)
        return row

    @staticmethod
    async def _counts(session: AsyncSession) -> dict[str, int]:
        rows = (
            await session.execute(
                select(AlertModel.state, func.count())
                .where(AlertModel.state.in_([s.value for s in OPEN_STATES]))
                .group_by(AlertModel.state)
            )
        ).all()
        return {str(state): int(n) for state, n in rows}

    async def _admin_ids(self) -> list[str]:
        async with self._sessions() as session:
            return list((await session.execute(select(UserModel.id).where(UserModel.is_admin.is_(True)))).scalars())

    async def _announce(self, view: AlertView, change: AlertChange, *, notify: bool) -> None:
        """Publish ``alert.changed`` for the admin panel and, when asked, put an entry in every admin's feed."""
        if self._bus is not None:
            try:
                await self._bus.publish(
                    EventType.ALERT_CHANGED,
                    {"change": change.value, "alert": view.model_dump(mode="json")},
                    source="alerts",
                )
            except Exception as exc:  # noqa: BLE001 - the alert is stored; the live update is best effort
                logger.debug("alerts: publish failed: {}", exc)
        if not notify or self._feed is None or not self._feed.enabled:
            return
        if change == AlertChange.FIRED:
            title, body, level = view.title, view.detail, LEVEL_OF[view.severity]
        else:
            title = RESOLVED_TITLES[view.rule].format(label=view.subject_label)
            body, level = "", NotificationLevel.INFO
        try:
            admins = await self._admin_ids()
        except Exception as exc:  # noqa: BLE001 - no admin list: no feed entries this time
            logger.debug("alerts: cannot list admins: {}", exc)
            return
        for admin_id in admins:
            try:
                await self._feed.record(
                    NewNotification(
                        user_id=admin_id,
                        kind=NotificationKind.ALERT,
                        level=level,
                        title=title,
                        body=body,
                        subject_type=SubjectType.ALERT,
                        subject_id=view.id,
                        device_id=view.subject_id if view.subject_type == AlertSubject.DEVICE else None,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - one admin's feed failing must not stop the others
                logger.debug("alerts: feed entry for {} failed: {}", admin_id, exc)

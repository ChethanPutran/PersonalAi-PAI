"""Admin alerts routes (design PAI-OBS-010): the alert list, acknowledge / resolve, the rules and their settings.

Admin only. Every route answers 404 "alerts are off on this server" when ``alerts.enabled`` is false. A rule change is
saved to the overrides file (like the Settings page) and applied to the running checks at once.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from pai.alerts.models import AlertPage, AlertState, AlertView, CheckReport, RulesOut, RuleUpdate
from pai.alerts.service import AlertNotFoundError, AlertService
from pai.api.dependencies import get_current_admin
from pai.api.routes.system import save_settings_changes
from pai.app_context import PAIAppContext, get_app_context
from pai.config.models.alerts import AlertRuleName, AlertSeverity

router = APIRouter(prefix="/admin/alerts", tags=["admin", "alerts"])

OFF_DETAIL = "alerts are off on this server"
NOT_FOUND_DETAIL = "no such alert"


def _service(context: PAIAppContext) -> AlertService:
    service: AlertService | None = getattr(context, "alerts", None)
    if service is None or not service.enabled:
        raise HTTPException(status_code=404, detail=OFF_DETAIL)
    return service


@router.get("")
async def list_alerts(
    state: AlertState | None = None,
    open_only: bool = Query(default=False, alias="open"),
    rule: AlertRuleName | None = None,
    severity: AlertSeverity | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    before: datetime | None = None,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> AlertPage:
    """Alerts, newest first: filter by state (or ``open=true`` for firing + acknowledged), rule and severity."""
    return await _service(context).page(
        state=state, open_only=open_only, rule=rule, severity=severity, limit=limit, before=before
    )


@router.post("/{alert_id}/acknowledge")
async def acknowledge_alert(
    alert_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> AlertView:
    """Mark a firing alert as seen. It stays open until the condition clears or an admin resolves it."""
    try:
        view = await _service(context).acknowledge(alert_id, admin_id)
    except AlertNotFoundError as exc:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL) from exc
    if context.admin is not None:
        context.admin.audit(admin_id, "alert_acknowledge", alert=alert_id, rule=view.rule.value)
    return view


@router.post("/{alert_id}/resolve")
async def resolve_alert(
    alert_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> AlertView:
    """Close an alert by hand. If its condition still holds, the next check opens a new one."""
    try:
        view = await _service(context).resolve(alert_id, admin_id)
    except AlertNotFoundError as exc:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL) from exc
    if context.admin is not None:
        context.admin.audit(admin_id, "alert_resolve", alert=alert_id, rule=view.rule.value)
    return view


@router.get("/rules")
async def alert_rules(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> RulesOut:
    """Every rule: its switch, threshold (with its unit), severity, feed switch, description and open alerts."""
    return await _service(context).rules()


@router.put("/rules/{rule}")
async def update_alert_rule(
    rule: AlertRuleName,
    body: RuleUpdate,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> RulesOut:
    """Change one rule: saved to the overrides file (validated with the real Config model first) and applied now."""
    service = _service(context)
    new_config = service.updated_config(rule, body)
    changes = body.model_dump(mode="json", exclude_none=True)
    if changes:
        await save_settings_changes(context, {f"alerts.rules.{rule.value}.{k}": v for k, v in changes.items()}, [])
        service.apply_config(new_config)
        # the running config really has these values now, so Settings does not list them as waiting for a restart
        context.running_settings = {**context.running_settings, "alerts": new_config.model_dump(mode="json")}
        if context.admin is not None:
            context.admin.audit(admin_id, "alert_rule_update", rule=rule.value, fields=",".join(sorted(changes)))
    return await service.rules()


@router.post("/check")
async def check_alerts_now(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> CheckReport:
    """Run every rule once now (the server also checks on its own every ``alerts.check_interval_seconds``)."""
    return await _service(context).check()

"""Admin Audit log: GET /api/v1/admin/audit (PAI-SEC-014).

Reads the security audit log (``SecurityManager.audit_logger.repository``), which today is the IN-MEMORY bounded
store (10 000 events, cleared on restart: design_docs ISS-0010). Admin only; read-only; rows carry only what the
events already hold (ids, reasons, scalar metadata without secret-looking keys), plus e-mails and device names the
admin can already see elsewhere in the panel.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from pai.api.dependencies import get_current_admin
from pai.app_context import PAIAppContext, get_app_context
from pai.security.audit.models import AuditEvent, AuditEventType
from pai.security.audit.repository import InMemoryAuditRepository
from pai.security.audit.view import (
    AUDIT_EXPORT_MAX,
    AUDIT_PAGE_MAX,
    AuditCategory,
    AuditNames,
    AuditOutcome,
    AuditPage,
    AuditQuery,
    query_rows,
)
from pai.storage.repositories.device import DeviceRepository
from pai.storage.repositories.user import UserRepository

router = APIRouter(prefix="/admin/audit", tags=["admin"], dependencies=[Depends(get_current_admin)])


def _events(context: PAIAppContext) -> tuple[list[AuditEvent], int]:
    security = getattr(context.orchestrator, "security_manager", None)
    repo = getattr(getattr(security, "audit_logger", None), "repository", None)
    if repo is None:
        return [], InMemoryAuditRepository.MAX_EVENTS
    return list(getattr(repo, "events", [])), int(getattr(repo, "max_events", InMemoryAuditRepository.MAX_EVENTS))


async def _names(context: PAIAppContext) -> AuditNames:
    """E-mails and device names for the ids in the log (best effort: an id stays an id)."""
    users: dict[str, str] = {}
    devices: dict[str, str] = {}
    try:
        async with context.database.session() as session:
            users = {u.id: u.email for u in await UserRepository(session).list_all() if u.email}
            devices = {d.id: d.name for d in await DeviceRepository(session).list_all() if getattr(d, "name", None)}
    except SQLAlchemyError as exc:  # names are a nicety; the log must still load without them
        logger.warning("audit log: names unavailable: {}", exc)
    return AuditNames(users, devices)


def _query(
    category: AuditCategory | None,
    outcome: AuditOutcome | None,
    kind: AuditEventType | None,
    user: str | None,
    since: datetime | None,
    until: datetime | None,
    q: str | None,
    routine: bool,
) -> AuditQuery:
    return AuditQuery(
        category=category,
        outcome=outcome,
        type=kind,
        user=user or None,
        since=since,
        until=until,
        q=(q or "").strip() or None,
        routine=routine,
    )


@router.get("", response_model=AuditPage)
async def audit_log(
    category: AuditCategory | None = None,
    outcome: AuditOutcome | None = None,
    kind: AuditEventType | None = Query(None, alias="type", description="One event type"),
    user: str | None = Query(None, description="An account id: what it did or what was done to it"),
    since: datetime | None = None,
    until: datetime | None = None,
    q: str | None = Query(None, max_length=200),
    routine: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=AUDIT_PAGE_MAX),
    context: PAIAppContext = Depends(get_app_context),
) -> AuditPage:
    """The audit log, newest first, filtered and paged. Kept in memory only: cleared on restart (ISS-0010)."""
    events, capacity = _events(context)
    query = _query(category, outcome, kind, user, since, until, q, routine)
    return query_rows(events, query, await _names(context), offset=offset, limit=limit, capacity=capacity)


@router.get("/export", response_model=AuditPage)
async def audit_export(
    category: AuditCategory | None = None,
    outcome: AuditOutcome | None = None,
    kind: AuditEventType | None = Query(None, alias="type", description="One event type"),
    user: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    q: str | None = Query(None, max_length=200),
    routine: bool = False,
    context: PAIAppContext = Depends(get_app_context),
) -> JSONResponse:
    """Every row matching the filters as a JSON download (the same rows the screen shows)."""
    events, capacity = _events(context)
    query = _query(category, outcome, kind, user, since, until, q, routine)
    page = query_rows(events, query, await _names(context), offset=0, limit=AUDIT_EXPORT_MAX, capacity=capacity)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return JSONResponse(
        page.model_dump(mode="json"),
        headers={"Content-Disposition": f'attachment; filename="pai-audit-{stamp}.json"'},
    )

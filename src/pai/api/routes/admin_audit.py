"""Admin Audit log: GET /api/v1/admin/audit (PAI-SEC-014).

Reads the security audit log (``SecurityManager.audit_logger.repository``): from the ``audit_events`` table when the
log is persisted (``security.audit.persist``, kept ``retention_days``), else (or when the database cannot be read)
from the bounded in-memory store. Admin only; read-only; rows carry only what the events already hold (ids, reasons,
scalar metadata without secret-looking keys), plus e-mails and device names the admin can already see in the panel.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from pai.api.dependencies import get_current_admin
from pai.app_context import PAIAppContext, get_app_context
from pai.security.audit.db_repository import DbAuditRepository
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


def _repository(context: PAIAppContext) -> Any:
    security = getattr(context.orchestrator, "security_manager", None)
    return getattr(getattr(security, "audit_logger", None), "repository", None)


async def _page(context: PAIAppContext, query: AuditQuery, *, offset: int, limit: int) -> AuditPage:
    """The page from the database when the log is persisted; the in-memory events otherwise or on a database error."""
    repo = _repository(context)
    names = await _names(context)
    if isinstance(repo, DbAuditRepository):
        try:
            return await repo.page(query, names, offset=offset, limit=limit)
        except SQLAlchemyError as exc:
            logger.warning("audit log: database unreadable, showing the in-memory events: {}", exc)
    events: list[AuditEvent] = list(getattr(repo, "events", []) or [])
    capacity = int(getattr(repo, "max_events", InMemoryAuditRepository.MAX_EVENTS))
    return query_rows(events, query, names, offset=offset, limit=limit, capacity=capacity)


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
    """The audit log, newest first, filtered and paged (from the database when persisted)."""
    query = _query(category, outcome, kind, user, since, until, q, routine)
    return await _page(context, query, offset=offset, limit=limit)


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
    """The rows matching the filters as a JSON download (the newest 10 000 at most)."""
    query = _query(category, outcome, kind, user, since, until, q, routine)
    page = await _page(context, query, offset=0, limit=AUDIT_EXPORT_MAX)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return JSONResponse(
        page.model_dump(mode="json"),
        headers={"Content-Disposition": f'attachment; filename="pai-audit-{stamp}.json"'},
    )

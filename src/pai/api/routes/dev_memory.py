"""Memory inspector: read what every memory layer holds and what each recall returned. DEVELOPMENT SERVERS ONLY.

Design: design_docs/05_memory_and_context/memory_inspector.md (PAI-MEM-010). Every route answers 404 unless ``app.environment ==
"development"`` AND ``admin.dev_tools`` is on (same gate as the Plugin Lab) and needs an admin. Every route reads (the one DELETE only empties the recall log) and
never writes or deletes a memory. An admin may look at any account's memory here, which
is why the gate is the dev switch and not the admin role alone.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_admin, get_db
from pai.api.routes.dev_plugins import require_dev_tools
from pai.app_context import PAIAppContext, get_app_context
from pai.memory import inspector
from pai.memory.inspector import DEFAULT_ITEMS, MAX_ITEMS, InspectLayer, LayerView, MemoryOverview, QuarantineView
from pai.memory.manager import MemoryManager
from pai.memory.recall_log import RecallRecord
from pai.storage.models import UserModel

router = APIRouter(prefix="/system/dev/memory", tags=["dev-memory"])
_GUARDS = [Depends(require_dev_tools), Depends(get_current_admin)]


class UserRef(BaseModel):
    id: str
    email: str
    display_name: str | None = None


class UsersOut(BaseModel):
    users: list[UserRef]


class RecallSummary(BaseModel):
    """One row of the recall list (no items; open one for the detail)."""

    id: str
    at: float
    user_id: str
    session_id: str | None
    trace_id: str | None
    query: str
    counts: dict[str, int]
    duration_ms: float
    has_prompt_block: bool


class RecallsOut(BaseModel):
    recalls: list[RecallSummary]


class QuarantineOut(BaseModel):
    quarantined: list[QuarantineView]


class ClearedOut(BaseModel):
    cleared: int


def _manager(context: PAIAppContext) -> MemoryManager:
    mm = getattr(context.orchestrator, "memory_manager", None)
    if not isinstance(mm, MemoryManager):
        raise HTTPException(503, "Memory is not available")
    return mm


def _summary(rec: RecallRecord) -> RecallSummary:
    return RecallSummary(
        id=rec.id,
        at=rec.at,
        user_id=rec.user_id,
        session_id=rec.session_id,
        trace_id=rec.trace_id,
        query=rec.query[:300],
        counts=rec.result.counts(),
        duration_ms=rec.duration_ms,
        has_prompt_block=rec.prompt_block is not None,
    )


@router.get("/users", dependencies=_GUARDS)
async def users(session: AsyncSession = Depends(get_db)) -> UsersOut:
    """Accounts whose memory can be looked at."""
    rows = (await session.execute(select(UserModel).order_by(UserModel.email))).scalars().all()
    return UsersOut(users=[UserRef(id=u.id, email=u.email, display_name=u.display_name) for u in rows])


@router.get("/overview", dependencies=_GUARDS)
async def overview(
    user_id: str = Query(min_length=1, max_length=64), context: PAIAppContext = Depends(get_app_context)
) -> MemoryOverview:
    """Row counts and availability of every layer for one account."""
    return await inspector.overview(_manager(context), user_id)


@router.get("/layers/{layer}", dependencies=_GUARDS)
async def layer(
    layer: InspectLayer,
    user_id: str = Query(min_length=1, max_length=64),
    limit: int = Query(DEFAULT_ITEMS, ge=1, le=MAX_ITEMS),
    q: str | None = Query(
        None, max_length=500, description="semantic layer only: search by meaning instead of listing"
    ),
    session_id: str | None = Query(None, max_length=64, description="short-term layer only"),
    context: PAIAppContext = Depends(get_app_context),
) -> LayerView:
    """The rows of one layer for one account."""
    return await inspector.read_layer(_manager(context), layer, user_id, limit=limit, query=q, session_id=session_id)


@router.get("/quarantine", dependencies=_GUARDS)
async def quarantine(
    user_id: str = Query(min_length=1, max_length=64), context: PAIAppContext = Depends(get_app_context)
) -> QuarantineOut:
    """Writes the guard refused for this account since the server started."""
    return QuarantineOut(quarantined=inspector.quarantine_views(_manager(context), user_id))


@router.get("/recalls", dependencies=_GUARDS)
async def recalls(
    user_id: str | None = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=200),
    context: PAIAppContext = Depends(get_app_context),
) -> RecallsOut:
    """The latest recalls (what a request's memory step asked for and got), newest first."""
    rows = _manager(context).recall_log.list(user_id=user_id, limit=limit)
    return RecallsOut(recalls=[_summary(r) for r in rows])


@router.get("/recalls/{recall_id}", dependencies=_GUARDS)
async def recall_detail(recall_id: str, context: PAIAppContext = Depends(get_app_context)) -> RecallRecord:
    """One recall in full: the question, every layer's items and the text formatted for the prompt."""
    rec = _manager(context).recall_log.get(recall_id)
    if rec is None:
        raise HTTPException(404, "Recall not found (the log keeps the latest 200 and is lost on restart)")
    return rec


@router.delete("/recalls", dependencies=_GUARDS)
async def clear_recalls(context: PAIAppContext = Depends(get_app_context)) -> ClearedOut:
    """Empty the recall log (it holds recalled text; this is only the log, no memory is touched)."""
    return ClearedOut(cleared=_manager(context).recall_log.clear())

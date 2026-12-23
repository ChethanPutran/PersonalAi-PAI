"""Skills: list, write and run step-by-step processes (PAI-ORCH-023). Owner only; someone else's skill is 404.

Running one is an ordinary chat request (``/run <name> ...``) through the chat route, so the session, the approvals, the
usage limit and the history are the same. Nothing here approves anything.
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_user
from pai.api.routes.chat import ChatRequest, ChatResponse, chat
from pai.app_context import PAIAppContext, get_app_context, get_db_session
from pai.llm.limits import UsageLimitExceeded
from pai.skills.models import LintIssue, ParameterValue, Skill, SkillDraft, SkillRunInfo
from pai.skills.service import MAX_RUNS_LISTED, SkillError, SkillService, run_command

router = APIRouter(prefix="/skills", tags=["skills"])


class SkillView(Skill):
    """A skill as the list shows it."""

    needs: list[str] = Field(default_factory=list)  # what is missing to run it
    last_run: SkillRunInfo | None = None


class DraftOut(BaseModel):
    """A skill PAI wrote that is not saved, and what the check says about it."""

    draft: SkillDraft
    issues: list[LintIssue]


class SkillsOut(BaseModel):
    """The caller's skills, then the built-in ones."""

    skills: list[SkillView]
    pending: DraftOut | None = None  # the draft PAI wrote last, while it is not saved


class DraftIn(BaseModel):
    """What PAI should write, or change in ``current``."""

    description: str
    current: SkillDraft | None = None


class SkillSaved(BaseModel):
    """A stored skill and what the check noticed."""

    skill: Skill
    warnings: list[LintIssue]


class SkillCheck(BaseModel):
    """What the check says about a draft that is not stored."""

    issues: list[LintIssue]


class SkillSwitch(BaseModel):
    """Whether a skill can be run."""

    enabled: bool


class SkillRunsOut(BaseModel):
    """The caller's runs, newest first."""

    runs: list[SkillRunInfo]


class SkillRunIn(BaseModel):
    """How to start a skill: from which device, in which chat, with which values."""

    device_id: str
    session_id: str | None = None
    parameters: dict[str, ParameterValue] = Field(default_factory=dict)


def _raise(exc: SkillError) -> NoReturn:
    detail = {"code": exc.code, "message": str(exc), "issues": [i.model_dump(mode="json") for i in exc.issues]}
    raise HTTPException(exc.status, detail=detail) from None


def get_skills(context: PAIAppContext = Depends(get_app_context)) -> SkillService:
    """The skill service; 403 ``skills_disabled`` while the server has skills switched off."""
    service = context.skills
    if service is None or not service.config.enabled:
        raise HTTPException(403, {"code": "skills_disabled", "message": "Skills are switched off on this server."})
    return service


@router.get("", response_model=SkillsOut)
async def list_skills(
    user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> SkillsOut:
    """The caller's skills and the built-in ones, with what each needs and how it last went."""
    skills = await service.list_all(user_id)
    needs, last = await service.needs(user_id, skills), await service.last_runs(user_id)
    pending = service.pending_draft(user_id)
    return SkillsOut(
        skills=[SkillView(**s.model_dump(by_alias=True), needs=needs[s.id], last_run=last.get(s.id)) for s in skills],
        pending=DraftOut(draft=pending.draft, issues=pending.issues) if pending is not None else None,
    )


@router.post("/draft", response_model=DraftOut)
async def draft_skill(
    body: DraftIn, user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> DraftOut:
    """Let PAI write a skill, or change one. The answer is a draft to review: only ``POST /skills`` stores it."""
    try:
        written = await service.draft(user_id, body.description, current=body.current)
    except SkillError as exc:
        _raise(exc)
    except UsageLimitExceeded as exc:
        raise HTTPException(429, {"code": "usage_limit_exceeded", "message": str(exc)}) from exc
    return DraftOut(draft=written.draft, issues=written.issues)


@router.delete("/draft", status_code=204)
async def discard_draft(
    user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> Response:
    """Forget the draft PAI wrote last."""
    service.discard_draft(user_id)
    return Response(status_code=204)


@router.post("", response_model=SkillSaved, status_code=201)
async def create_skill(
    draft: SkillDraft, user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> SkillSaved:
    """Store a new skill. 422 ``skill_invalid`` with every finding when the check refuses it."""
    try:
        skill, issues = await service.create(user_id, draft)
    except SkillError as exc:
        _raise(exc)
    return SkillSaved(skill=skill, warnings=issues)


@router.post("/check", response_model=SkillCheck)
async def check_skill(
    draft: SkillDraft, user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> SkillCheck:
    """What the check says about a draft; nothing is stored."""
    return SkillCheck(issues=await service.check(user_id, draft))


@router.get("/runs", response_model=SkillRunsOut)
async def list_runs(
    skill_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=MAX_RUNS_LISTED),
    user_id: str = Depends(get_current_user),
    service: SkillService = Depends(get_skills),
) -> SkillRunsOut:
    """The caller's runs, newest first."""
    return SkillRunsOut(runs=await service.runs(user_id, skill_id=skill_id, limit=limit))


@router.get("/{skill_id}", response_model=Skill)
async def get_skill(
    skill_id: str, user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> Skill:
    """One skill."""
    try:
        return await service.get(user_id, skill_id)
    except SkillError as exc:
        _raise(exc)


@router.put("/{skill_id}", response_model=SkillSaved)
async def update_skill(
    skill_id: str,
    draft: SkillDraft,
    user_id: str = Depends(get_current_user),
    service: SkillService = Depends(get_skills),
) -> SkillSaved:
    """Replace the content of one of the caller's skills (its version goes up by one)."""
    try:
        skill, issues = await service.update(user_id, skill_id, draft)
    except SkillError as exc:
        _raise(exc)
    return SkillSaved(skill=skill, warnings=issues)


@router.put("/{skill_id}/enabled", response_model=Skill)
async def switch_skill(
    skill_id: str,
    body: SkillSwitch,
    user_id: str = Depends(get_current_user),
    service: SkillService = Depends(get_skills),
) -> Skill:
    """Switch one of the caller's skills on or off."""
    try:
        return await service.set_enabled(user_id, skill_id, body.enabled)
    except SkillError as exc:
        _raise(exc)


@router.delete("/{skill_id}", status_code=204)
async def delete_skill(
    skill_id: str, user_id: str = Depends(get_current_user), service: SkillService = Depends(get_skills)
) -> Response:
    """Delete one of the caller's skills and its run records."""
    try:
        await service.delete(user_id, skill_id)
    except SkillError as exc:
        _raise(exc)
    return Response(status_code=204)


@router.post("/{skill_id}/run", response_model=ChatResponse)
async def run_skill(
    skill_id: str,
    body: SkillRunIn,
    response: Response,
    user_id: str = Depends(get_current_user),
    service: SkillService = Depends(get_skills),
    context: PAIAppContext = Depends(get_app_context),
    db_session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
) -> ChatResponse:
    """Run a skill and answer when it ended. To follow the steps live, send the same ``/run`` message to
    ``POST /chat/stream``. A value or a service that is missing is refused here, before anything is stored."""
    try:
        skill = await service.get(user_id, skill_id)
        await service.prepare(user_id, skill, body.parameters)
    except SkillError as exc:
        _raise(exc)
    request = ChatRequest(
        device_id=body.device_id, session_id=body.session_id, message=run_command(skill, body.parameters)
    )
    return await chat(request, response, user_id, context.orchestrator, db_session, idempotency_key)

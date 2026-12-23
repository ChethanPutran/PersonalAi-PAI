"""Admin Skills page (PAI-ORCH-023 5.6): how the skills that come with PAI are used, and totals of people's own. Read only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from pai.api.dependencies import get_current_admin
from pai.app_context import PAIAppContext, get_app_context
from pai.skills.models import SkillsOverview

router = APIRouter(prefix="/admin/skills", tags=["admin"], dependencies=[Depends(get_current_admin)])


@router.get("", response_model=SkillsOverview)
async def skills_overview(context: PAIAppContext = Depends(get_app_context)) -> SkillsOverview:
    """Use and failure counts, also while skills are switched off. Never the name or text of a person's skill."""
    if context.skills is None:
        raise HTTPException(404, "skills are not available on this server")
    return await context.skills.overview()

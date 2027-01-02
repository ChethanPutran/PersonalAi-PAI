"""The caller's suggestions and levels (PAI-AGT-008 5.7). Owner only; someone else's id is "not found".

Nothing here can be reached from chat or a capability: a text PAI reads must not be able to raise a level.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from pai.api.dependencies import get_current_user
from pai.suggestions.models import LevelSettings, QuietHours, Suggestion, SuggestionKind, SuggestionLevel
from pai.suggestions.service import SuggestionService

router = APIRouter(prefix="/suggestions", tags=["suggestions"])

_OFF = "suggestions are off on this server"


class SuggestionList(BaseModel):
    suggestions: list[Suggestion]


class LevelsIn(BaseModel):
    """Only what is given changes."""

    levels: dict[SuggestionKind, SuggestionLevel] = {}
    quiet_hours: QuietHours | None = None
    clear_quiet_hours: bool = False


def _service(request: Request) -> SuggestionService:
    service: SuggestionService | None = getattr(request.app.state.context, "suggestions", None)
    if service is None or not service.enabled:
        raise HTTPException(404, _OFF)
    return service


@router.get("", response_model=SuggestionList)
async def list_suggestions(request: Request, user_id: str = Depends(get_current_user)) -> SuggestionList:
    """The offers that wait for an answer."""
    return SuggestionList(suggestions=await _service(request).open(user_id))


@router.post("/{suggestion_id}/dismiss")
async def dismiss_suggestion(
    suggestion_id: str, request: Request, user_id: str = Depends(get_current_user)
) -> dict[str, bool]:
    if not await _service(request).dismiss(user_id, suggestion_id):
        raise HTTPException(404, "no open suggestion with this id")
    return {"dismissed": True}


@router.get("/levels", response_model=LevelSettings)
async def get_levels(request: Request, user_id: str = Depends(get_current_user)) -> LevelSettings:
    return await _service(request).levels(user_id)


@router.put("/levels", response_model=LevelSettings)
async def put_levels(payload: LevelsIn, request: Request, user_id: str = Depends(get_current_user)) -> LevelSettings:
    return await _service(request).set_levels(
        user_id, payload.levels, quiet_hours=payload.quiet_hours, clear_quiet=payload.clear_quiet_hours
    )

"""Saved prompts: requests the user keeps to run again.

The server only stores the user's own words (owner only; someone else's prompt is 404). Running one again is done by
the app: it puts the text into the normal chat input, so planning, authorization and approvals all happen at run time
as for any request. Nothing here executes anything, and no approval is ever saved with a prompt.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_user, get_db
from pai.models.saved_prompt import (
    MAX_SAVED_PROMPT_TITLE_CHARS,
    MAX_SAVED_PROMPTS_PER_USER,
    SavedPromptIn,
    SavedPromptOut,
    SavedPromptsOut,
)
from pai.storage.models import SavedPromptModel
from pai.storage.repositories.saved_prompt import SavedPromptLimitError, SavedPromptRepository

router = APIRouter(prefix="/saved-prompts", tags=["saved-prompts"])

_NOT_FOUND = "saved prompt not found"


def _out(row: SavedPromptModel) -> SavedPromptOut:
    return SavedPromptOut(
        id=row.id, title=row.title, text=row.text, created_at=row.created_at, last_used_at=row.last_used_at
    )


def _title_from(text: str) -> str:
    """A title for a prompt saved without one: its first line, cut to the title limit."""
    first = text.strip().splitlines()[0] if text.strip() else ""
    return first[:MAX_SAVED_PROMPT_TITLE_CHARS]


@router.get("", response_model=SavedPromptsOut)
async def list_saved_prompts(
    user_id: str = Depends(get_current_user), session: AsyncSession = Depends(get_db)
) -> SavedPromptsOut:
    """The caller's saved prompts, most recently used first."""
    rows = await SavedPromptRepository(session).list_for_user(user_id)
    return SavedPromptsOut(prompts=[_out(r) for r in rows], count=len(rows))


@router.post("", response_model=SavedPromptOut, status_code=201)
async def save_prompt(
    payload: SavedPromptIn, user_id: str = Depends(get_current_user), session: AsyncSession = Depends(get_db)
) -> SavedPromptOut:
    """Keep a request to run again. A blank text is refused; a blank title is taken from the text."""
    text = payload.text.strip()
    if not text:
        raise HTTPException(422, "A saved prompt needs some text.")
    try:
        row = await SavedPromptRepository(session).create(
            user_id, text, payload.title.strip() or _title_from(text), limit=MAX_SAVED_PROMPTS_PER_USER
        )
    except SavedPromptLimitError as err:
        raise HTTPException(
            409,
            detail={
                "code": "saved_prompt_limit",
                "message": f"You can keep up to {MAX_SAVED_PROMPTS_PER_USER} saved prompts. Delete one first.",
            },
        ) from err
    return _out(row)


@router.post("/{prompt_id}/used", response_model=SavedPromptOut)
async def mark_prompt_used(
    prompt_id: str, user_id: str = Depends(get_current_user), session: AsyncSession = Depends(get_db)
) -> SavedPromptOut:
    """Note that the user ran this prompt again (it moves to the top of the list). Does not run anything."""
    row = await SavedPromptRepository(session).mark_used(user_id, prompt_id)
    if row is None:
        raise HTTPException(404, _NOT_FOUND)
    return _out(row)


@router.delete("/{prompt_id}", status_code=204)
async def delete_saved_prompt(
    prompt_id: str, user_id: str = Depends(get_current_user), session: AsyncSession = Depends(get_db)
) -> Response:
    """Delete one of the caller's saved prompts."""
    if not await SavedPromptRepository(session).delete(user_id, prompt_id):
        raise HTTPException(404, _NOT_FOUND)
    return Response(status_code=204)

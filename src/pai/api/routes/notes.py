"""Notes API: the app's read-only view of the user's own notes. Writing is done by asking PAI (notes.create, ...)."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.notes.store import NoteError

router = APIRouter(prefix="/notes", tags=["notes"])

MAX_LIMIT = 200


def _store(context: PAIAppContext):
    if getattr(context, "notes", None) is None:
        raise HTTPException(503, "notes are not available on this server")
    return context.notes


@router.get("")
async def list_notes(query: str = Query("", max_length=200), tag: str = Query("", max_length=40),
                     limit: int = Query(100, ge=1, le=MAX_LIMIT), user_id: str = Depends(get_current_user),
                     context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    """The caller's notes, newest first, with their full text. `query` matches title, text and tags; `tag` filters by one tag."""
    notes = await _store(context).list(user_id, query=query.strip(), tag=tag.strip(), limit=limit)
    return {"notes": notes, "count": len(notes)}


@router.get("/{note_id}")
async def get_note(note_id: str, user_id: str = Depends(get_current_user),
                   context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    try:
        return await _store(context).get(user_id, note_id)
    except NoteError:                      # someone else's note reads as not found
        raise HTTPException(404, "note not found") from None

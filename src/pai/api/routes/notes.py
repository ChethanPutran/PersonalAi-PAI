"""Notes API: the app's view of the user's own notes: list/read, and create/edit/delete done by the user themself in the
app (the same store the notes.* capabilities use; someone else's note is always 404). Asking PAI still works too."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.notes.plugin import NOTES_PLUGIN_ID
from pai.notes.store import NoteError

NOTES_PLUGIN_DISABLED_MESSAGE = "The Notes plugin is turned off. Turn it on in Plugins to use your notes."


async def require_notes_enabled(user_id: str = Depends(get_current_user),
                                context: PAIAppContext = Depends(get_app_context)) -> None:
    """Every notes route needs the user's own Notes switch on (the same switch the notes.* capabilities obey)."""
    if not await context.orchestrator.plugin_manager.is_enabled_for_user(user_id, NOTES_PLUGIN_ID):
        raise HTTPException(403, detail={"code": "notes_plugin_disabled", "message": NOTES_PLUGIN_DISABLED_MESSAGE})


router = APIRouter(prefix="/notes", tags=["notes"], dependencies=[Depends(require_notes_enabled)])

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


class NoteIn(BaseModel):
    title: str = Field(..., max_length=200)
    body: str = ""
    tags: List[str] = Field(default_factory=list, max_length=20)


class NotePatch(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    body: Optional[str] = None
    tags: Optional[List[str]] = Field(None, max_length=20)


def _check(store, title: Optional[str], body: Optional[str]) -> None:
    if title is not None and not title.strip():
        raise HTTPException(422, "A note needs a title.")
    limit = getattr(store, "max_chars", 20_000)
    if body is not None and len(body.strip()) > limit:
        raise HTTPException(422, f"The text is too long (limit {limit} characters).")


@router.post("", status_code=201)
async def create_note(payload: NoteIn, user_id: str = Depends(get_current_user),
                      context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    store = _store(context)
    _check(store, payload.title, payload.body)
    try:
        return await store.create(user_id, payload.title.strip(), payload.body.strip(), payload.tags)
    except NoteError as exc:               # over the per-user quota
        raise HTTPException(409, str(exc)) from None


@router.put("/{note_id}")
async def update_note(note_id: str, payload: NotePatch, user_id: str = Depends(get_current_user),
                      context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    """Rename and/or edit the text or tags. Only the fields sent change."""
    store = _store(context)
    fields = {k: v for k, v in payload.model_dump(exclude_none=True).items()}
    if not fields:
        raise HTTPException(422, "Nothing to change: give a title, text or tags.")
    _check(store, fields.get("title"), fields.get("body"))
    for k in ("title", "body"):
        if k in fields:
            fields[k] = fields[k].strip()
    try:
        return await store.update(user_id, note_id, fields)
    except NoteError:
        raise HTTPException(404, "note not found") from None


@router.delete("/{note_id}")
async def delete_note(note_id: str, user_id: str = Depends(get_current_user),
                      context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    store = _store(context)
    try:
        links = (await store.get(user_id, note_id)).get("links", [])
        await store.delete(user_id, note_id)
    except NoteError:
        raise HTTPException(404, "note not found") from None
    for other in links:                    # drop the now dangling links on the other side
        try:
            o = await store.get(user_id, other)
            await store.update(user_id, other, {"links": [x for x in o.get("links", []) if x != note_id]})
        except NoteError:
            pass
    return {"deleted": note_id}

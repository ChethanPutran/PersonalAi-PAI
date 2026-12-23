"""The to-do API: the user's own list in the app and on the web, the same store the ``todo.*`` capabilities use.
Someone else's item is always 404; 403 ``todo_plugin_disabled`` while the user's To-do switch is off."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.todo.models import (
    MAX_SHOWN,
    DueFilter,
    TodoChange,
    TodoDraft,
    TodoError,
    TodoItem,
    TodoNotFoundError,
    TodoPage,
)
from pai.todo.plugin import TODO_PLUGIN_ID
from pai.todo.store import TodoStore

router = APIRouter(prefix="/todos", tags=["todo"])

UserId = Annotated[str, Depends(get_current_user)]


async def _store(user_id: UserId, context: Annotated[PAIAppContext, Depends(get_app_context)]) -> TodoStore:
    """The store, for a user whose To-do switch is on (the switch the capabilities obey)."""
    if not await context.orchestrator.plugin_manager.is_enabled_for_user(user_id, TODO_PLUGIN_ID):
        message = "The To-do plugin is turned off. Turn it on in Plugins to use your list."
        raise HTTPException(403, detail={"code": "todo_plugin_disabled", "message": message})
    if context.todos is None:
        raise HTTPException(503, "to-dos are not available on this server")
    return context.todos


Store = Annotated[TodoStore, Depends(_store)]


def _refused(error: TodoError) -> HTTPException:
    return HTTPException(404 if isinstance(error, TodoNotFoundError) else 422, str(error))


@router.get("")
async def list_todos(
    store: Store,
    user_id: UserId,
    list_name: Annotated[str, Query(alias="list", max_length=60)] = "",
    due: DueFilter = DueFilter.ANY,
    done: bool = False,
    limit: Annotated[int, Query(ge=1, le=MAX_SHOWN)] = MAX_SHOWN,
) -> TodoPage:
    """Open items, the soonest due first; ``done=true`` gives the ticked-off ones, the newest first."""
    return await store.page(user_id, list_name=list_name, due=due, done=done, limit=limit)


@router.post("", status_code=201)
async def add_todo(payload: TodoDraft, store: Store, user_id: UserId) -> TodoItem:
    """Add one item."""
    try:
        return (await store.add(user_id, [payload]))[0]
    except TodoError as exc:
        raise _refused(exc) from exc


@router.patch("/{todo_id}")
async def change_todo(todo_id: str, payload: TodoChange, store: Store, user_id: UserId) -> TodoItem:
    """Change, tick off (``done``) or reopen an item. Only the fields sent change; ``due: null`` clears the date."""
    try:
        return await store.change(user_id, todo_id, payload, by_id=True)
    except TodoError as exc:
        raise _refused(exc) from exc


@router.delete("/{todo_id}", status_code=204)
async def delete_todo(todo_id: str, store: Store, user_id: UserId) -> None:
    """Delete an item and its reminder for good."""
    try:
        await store.remove(user_id, todo_id, by_id=True)
    except TodoError as exc:
        raise _refused(exc) from exc

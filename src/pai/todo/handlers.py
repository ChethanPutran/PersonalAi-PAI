"""The capabilities of the built-in ``todo`` plugin: handlers and schemas (declared in ``pai.todo.plugin``)."""

from __future__ import annotations

from typing import Any

from pai.common.extent import COUNTED, counted
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.todo.models import (
    DEFAULT_LIST,
    MAX_ADD,
    MAX_LIST_NAME,
    MAX_NOTE,
    MAX_SHOWN,
    MAX_TITLE,
    DueFilter,
    TodoChange,
    TodoDraft,
    TodoError,
    TodoItem,
)
from pai.todo.store import TodoStore

_DEFAULT_SHOWN = 50
_TEXT: dict[str, Any] = {"type": "string"}
_ITEM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": _TEXT,
        "title": _TEXT,
        "note": _TEXT,
        "list": _TEXT,
        "due": {"type": ["string", "null"]},
        "overdue": {"type": "boolean"},
        "remind": {"type": "boolean"},
        "done": {"type": "boolean"},
        "created_at": _TEXT,
        "done_at": {"type": ["string", "null"]},
    },
}
_ITEMS: dict[str, Any] = {"items": {"type": "array", "items": _ITEM}, "count": {"type": "integer"}}

_ID = {"type": "string", "description": "The to-do's id from todo.list, or its title as the user said it."}
_NOTE = {"type": "string", "description": f"More about it, at most {MAX_NOTE} characters."}
_LIST = {
    "type": "string",
    "description": f"The list's name, at most {MAX_LIST_NAME} characters, such as Shopping. Without it: {DEFAULT_LIST}.",
}
_DUE = {
    "type": "string",
    "description": "A day (2026-12-24), or a time in the user's local time (2026-12-24T17:00) when one was given.",
}
_REMIND = {
    "type": "boolean",
    "description": "True when the user wants a reminder: at the due time, or at 09:00 on a due day. Needs `due`.",
}


def _object(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required)}


def _plain(item: TodoItem) -> dict[str, Any]:
    return item.model_dump(mode="json")


def build_todo_capabilities(store: TodoStore) -> list[BuiltinCapability]:
    """The ``todo.*`` family over one store."""

    async def _add(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        titles = params.get("titles")
        titles = [titles] if isinstance(titles, str) else list(titles or [])
        if not 1 <= len(titles) <= MAX_ADD:
            raise TodoError(f"Give 1 to {MAX_ADD} things to add.")
        shared = {k: params[k] for k in ("note", "list", "due", "remind") if params.get(k) is not None}
        items = await store.add(user_id, [TodoDraft(title=str(title), **shared) for title in titles])
        return {"items": [_plain(item) for item in items], "count": len(items)}

    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        page = await store.page(
            user_id,
            list_name=str(params.get("list") or ""),
            due=DueFilter(params.get("due") or DueFilter.ANY),
            done=bool(params.get("done")),
            limit=max(1, min(int(params.get("limit") or _DEFAULT_SHOWN), MAX_SHOWN)),
        )
        return {**counted(len(page.items), page.count), **page.model_dump(mode="json")}

    async def _update(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        fields = {k: params[k] for k in ("title", "note", "list", "due", "remind") if k in params}
        return _plain(await store.change(user_id, str(params["id"]), TodoChange(**fields)))

    async def _complete(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        return _plain(await store.change(user_id, str(params["id"]), TodoChange(done=True)))

    async def _reopen(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        return _plain(await store.change(user_id, str(params["id"]), TodoChange(done=False)))

    async def _delete(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        item = await store.remove(user_id, str(params["id"]))
        return {"deleted": item.id, "title": item.title}

    return [
        BuiltinCapability(
            "todo.add",
            "Add one or several things to the user's own TO-DO list, or to a named list such as Shopping, with an optional "
            "due day or time and a reminder. When the user only wants to be reminded and names no list, use schedule.create.",
            _object(
                {
                    "titles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": MAX_ADD,
                        "description": f"The things to do, one short text each (at most {MAX_TITLE} characters).",
                    },
                    "note": _NOTE,
                    "list": _LIST,
                    "due": _DUE,
                    "remind": _REMIND,
                },
                "titles",
            ),
            _add,
            output={"type": "object", "properties": _ITEMS},
        ),
        BuiltinCapability(
            "todo.list",
            "Show the user's to-dos: the open ones, soonest due first, or the done ones. Can narrow to one list and to "
            "what is due today, overdue or due in the next 7 days. These are not PAI's own jobs (task.list).",
            _object(
                {
                    "list": {"type": "string", "description": "Only this list. Without it: all lists."},
                    "due": {
                        "type": "string",
                        "enum": [str(d) for d in DueFilter],
                        "default": str(DueFilter.ANY),
                        "description": "today, overdue, week (today and the next 6 days) or any (the default).",
                    },
                    "done": {
                        "type": "boolean",
                        "description": "True shows what was ticked off instead of what is open.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_SHOWN,
                        "description": f"Most to-dos to return (1 to {MAX_SHOWN}, default {_DEFAULT_SHOWN}).",
                    },
                }
            ),
            _list,
            output={"type": "object", "properties": {**COUNTED, **_ITEMS, "lists": {"type": "array", "items": _TEXT}}},
        ),
        BuiltinCapability(
            "todo.update",
            "Change one to-do: its title, note, list, due date or reminder. Only the fields given change. A new due date "
            "moves the reminder it has. Returns the whole to-do.",
            _object(
                {
                    "id": _ID,
                    "title": {"type": "string", "description": f"The new title, at most {MAX_TITLE} characters."},
                    "note": _NOTE,
                    "list": {"type": "string", "description": "The list to move it to."},
                    "due": {
                        "type": "string",
                        "description": "The new day (2026-12-24) or local time (2026-12-24T17:00); empty for no due date.",
                    },
                    "remind": {
                        "type": "boolean",
                        "description": "True sets a reminder for the due date, false drops it.",
                    },
                },
                "id",
            ),
            _update,
            output=_ITEM,
        ),
        BuiltinCapability(
            "todo.complete",
            "Tick off one of the user's to-dos as done, which also drops its reminder. It stays under the done ones and "
            "can be reopened.",
            _object({"id": _ID}, "id"),
            _complete,
            output=_ITEM,
        ),
        BuiltinCapability(
            "todo.reopen",
            "Put a to-do that was ticked off back on the list as something still to do. A reminder it had does not come back.",
            _object({"id": _ID}, "id"),
            _reopen,
            output=_ITEM,
        ),
        BuiltinCapability(
            "todo.delete",
            "Delete one of the user's to-dos for good, with its reminder. Cannot be undone; the user is asked first. For "
            "something that is done use todo.complete.",
            _object(
                {"id": {"type": "string", "description": "The to-do's id from todo.list, or its whole title."}}, "id"
            ),
            _delete,
            requires_confirmation=True,
            confirmation_reason="This permanently deletes your to-do.",
            output={"type": "object", "properties": {"deleted": _TEXT, "title": _TEXT}},
        ),
    ]

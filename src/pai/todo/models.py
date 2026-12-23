"""The to-do list's data: what an item looks like outside the store, and what may be asked of it."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

MAX_TITLE = 200
MAX_NOTE = 2000
MAX_LIST_NAME = 60
MAX_OPEN = 2000
MAX_ADD = 50
MAX_SHOWN = 200
DEFAULT_LIST = "To-do"


class TodoError(ValueError):
    """A request the list refuses, in words for the user."""


class TodoNotFoundError(TodoError):
    """No such item, or someone else's."""


class DueFilter(StrEnum):
    """Which items by their due day, in the user's own time zone."""

    ANY = "any"
    TODAY = "today"
    OVERDUE = "overdue"
    WEEK = "week"


class TodoItem(BaseModel):
    """One item, with its times in the user's time zone."""

    id: str
    title: str
    note: str = ""
    list: str = DEFAULT_LIST
    due: str | None = Field(None, description="A day (2026-12-24) or a local time (2026-12-24T17:00+05:30).")
    overdue: bool = False
    remind: bool = Field(False, description="A reminder is waiting to go off.")
    done: bool = False
    created_at: datetime
    done_at: datetime | None = None


class TodoPage(BaseModel):
    """The items that match, the first ones only when there are many."""

    items: list[TodoItem]
    count: int = Field(description="How many match, also when fewer are shown.")
    lists: list[str] = Field(description="The names of all the user's lists with something open.")


class TodoDraft(BaseModel):
    """What the user gives for a new item. `due` is a day or a time; a time without a zone is the user's own."""

    title: str
    note: str = ""
    list: str = DEFAULT_LIST
    due: str | None = None
    remind: bool = False


class TodoChange(BaseModel):
    """A change to one item: only the fields that were given count. An empty `due` takes the due date away."""

    title: str | None = None
    note: str | None = None
    list: str | None = None
    due: str | None = None
    remind: bool | None = None
    done: bool | None = None

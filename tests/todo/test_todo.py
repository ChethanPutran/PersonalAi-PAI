"""The to-do list through its capabilities, on a real database: due days in the user's zone, finding an item by its
words, and a reminder that lives and dies with its item."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from jsonschema import validate
from sqlalchemy import select

from pai.storage.models import ScheduleModel, UserModel
from pai.todo.handlers import build_todo_capabilities
from pai.todo.models import MAX_OPEN, TodoDraft, TodoError
from pai.todo.store import TodoStore

#: 20:00 UTC on the 23rd is already 01:30 on the 24th in India.
NIGHT = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)


@dataclass
class Todo:
    """The list as the planner calls it. Every result is checked against its declared shape."""

    sessions: Any
    now: datetime = NIGHT
    user: str = "ana"
    store: TodoStore = field(init=False)

    def __post_init__(self) -> None:
        self.store = TodoStore(self.sessions, default_timezone="UTC", now=lambda: self.now)
        self.capabilities = {c.id: c for c in build_todo_capabilities(self.store)}

    async def __call__(self, action: str, *, user: str = "", **params: Any) -> dict[str, Any]:
        capability = self.capabilities[f"todo.{action}"]
        validate(params, capability.parameters)
        result = await capability.handler(params, user_id=user or self.user)
        validate(result, capability.output)
        return result

    async def add(self, *titles: str, **params: Any) -> dict[str, Any]:
        return (await self("add", titles=list(titles), **params))["items"][0]

    async def titles(self, **params: Any) -> list[str]:
        return [item["title"] for item in (await self("list", **params))["items"]]

    async def reminders(self) -> list[tuple[str, str]]:
        async with self.sessions() as session:
            rows = await session.scalars(select(ScheduleModel).order_by(ScheduleModel.fire_at))
            return [(row.title, row.next_fire_at.strftime("%d %H:%M")) for row in rows]


@pytest.fixture
async def todo(session_factory: Any) -> Todo:
    async with session_factory() as session:
        for user, zone in (("ana", "Asia/Kolkata"), ("ben", None)):
            session.add(UserModel(id=user, email=f"{user}@example.com", hashed_password="x", timezone=zone))
        await session.commit()
    return Todo(session_factory)


async def test_due_days_are_the_users_own_not_the_servers(todo: Todo) -> None:
    for title, due in (
        ("yesterday", "2026-12-23"),
        ("today", "2026-12-24"),
        ("earlier today", "2026-12-24T01:00"),
        ("in six days", "2026-12-30"),
        ("in a week", "2026-12-31"),
    ):
        await todo.add(title, due=due)
    await todo.add("whenever")
    assert await todo.titles() == ["yesterday", "earlier today", "today", "in six days", "in a week", "whenever"]
    assert await todo.titles(due="today") == ["earlier today", "today"]
    assert await todo.titles(due="overdue") == ["yesterday", "earlier today"]
    assert await todo.titles(due="week") == ["earlier today", "today", "in six days"]

    await todo("add", user="ben", titles=["his"], due="2026-12-23")  # no zone of his own: the server's, still the 23rd
    page = await todo("list", user="ben", due="today")
    assert [(i["title"], i["overdue"]) for i in page["items"]] == [("his", False)]


async def test_a_time_is_read_in_the_users_zone_and_shown_in_it(todo: Todo) -> None:
    assert (await todo.add("call", due="2026-12-24T17:00"))["due"] == "2026-12-24T17:00+05:30"
    assert (await todo.add("call abroad", due="2026-12-24T17:00Z"))["due"] == "2026-12-24T22:30+05:30"
    for bad in ("tomorrow", "2026-13-01", "2026-1-1"):
        with pytest.raises(TodoError, match="as a day"):
            await todo.add("x", due=bad)
    assert len(await todo.titles()) == 2


async def test_several_things_go_on_a_named_list_whatever_its_spelling(todo: Todo) -> None:
    await todo.add("Milk", "Eggs", list="Shopping")
    assert (await todo.add("Bread", list="shopping list"))["list"] == "Shopping"
    assert (await todo.add("Taxes", list="my todo"))["list"] == "my todo"
    assert (await todo.add("Post", list="to-do list"))["list"] == "To-do"
    page = await todo("list", list="SHOPPING", limit=2)
    assert ([i["title"] for i in page["items"]], page["count"]) == (["Milk", "Eggs"], 3)
    assert page["lists"] == ["Shopping", "To-do", "my todo"]


async def test_an_item_is_found_by_its_words_and_a_doubt_changes_nothing(todo: Todo) -> None:
    await todo.add("Buy milk", "Buy bread", "दूध लाना")
    assert (await todo("complete", id="milk"))["title"] == "Buy milk"
    assert (await todo("complete", id="दूध"))["title"] == "दूध लाना"
    await todo.add("Bake bread")
    with pytest.raises(TodoError, match=r"More than one.*Buy bread.*Bake bread"):
        await todo("complete", id="bread")
    assert sorted(await todo.titles()) == ["Bake bread", "Buy bread"]
    with pytest.raises(TodoError, match="not found"):
        await todo("delete", id="bake")  # deleting needs the whole title
    with pytest.raises(TodoError, match="not found"):
        await todo("complete", id="!")
    assert (await todo("delete", id="bake bread"))["title"] == "Bake bread"


async def test_ticked_off_things_can_be_seen_and_reopened(todo: Todo) -> None:
    await todo.add("Buy milk", due="2026-12-01")
    done = await todo("complete", id="buy milk")
    assert (done["done"], done["overdue"]) == (True, False) and done["done_at"]
    assert (await todo.titles(), await todo.titles(done=True)) == ([], ["Buy milk"])
    await todo.add("Buy milk")  # the same thing again next week
    assert (await todo("reopen", id="buy milk"))["overdue"] is True
    assert await todo.titles(done=True) == []


async def test_a_reminder_follows_its_item(todo: Todo) -> None:
    await todo.add("call", due="2026-12-24T17:00", remind=True)
    await todo.add("rent", due="2026-12-25", remind=True)
    assert await todo.reminders() == [("call", "24 11:30"), ("rent", "25 03:30")]  # 17:00 and 09:00 in India

    moved = await todo("update", id="call", due="2026-12-26T10:00", title="call mum")
    assert moved["remind"] and await todo.reminders() == [("rent", "25 03:30"), ("call mum", "26 04:30")]
    await todo("complete", id="call mum")
    assert not (await todo("reopen", id="call mum"))["remind"]
    await todo("delete", id="rent")
    assert await todo.reminders() == []

    assert (await todo("update", id="call mum", remind=True))["remind"]
    assert not (await todo("update", id="call mum", due=""))["remind"]
    assert await todo.reminders() == []


async def test_a_reminder_that_makes_no_sense_is_refused_and_nothing_is_added(todo: Todo) -> None:
    with pytest.raises(TodoError, match="needs a due date"):
        await todo.add("a", remind=True)
    with pytest.raises(TodoError, match="already passed"):
        await todo.add("a", due="2026-12-24T01:00", remind=True)
    assert (await todo.titles(), await todo.reminders()) == ([], [])


async def test_a_reminder_deleted_in_reminders_is_not_shown_as_waiting(todo: Todo) -> None:
    await todo.add("call", due="2026-12-24T17:00", remind=True)
    async with todo.sessions() as session:
        await session.delete((await session.scalars(select(ScheduleModel))).one())
        await session.commit()
    assert not (await todo("list"))["items"][0]["remind"]
    assert not (await todo("update", id="call", due="2026-12-27"))["remind"]


async def test_nobody_else_sees_or_changes_an_item(todo: Todo) -> None:
    mine = await todo.add("secret", due="2026-12-25", remind=True)
    assert (await todo("list", user="ben"))["count"] == 0
    for action in ("complete", "delete", "reopen", "update"):
        for ref in (mine["id"], "secret"):
            with pytest.raises(TodoError, match="not found"):
                await todo(action, user="ben", id=ref, **({"title": "x"} if action == "update" else {}))
    assert (await todo.titles(), len(await todo.reminders())) == (["secret"], 1)


async def test_limits(todo: Todo) -> None:
    for bad in (
        {"title": " "},
        {"title": "x" * 201},
        {"title": "x", "note": "n" * 2001},
        {"title": "x", "list": "l" * 61},
    ):
        with pytest.raises(TodoError):
            await todo.store.add("ana", [TodoDraft(**bad)])
    await todo.store.add("ana", [TodoDraft(title=f"t{n}") for n in range(MAX_OPEN)])
    with pytest.raises(TodoError, match="at most"):
        await todo.add("one more")
    with pytest.raises(TodoError, match="Nothing to change"):
        await todo("update", id="t1")

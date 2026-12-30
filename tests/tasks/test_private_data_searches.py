"""A web search asks first once it could carry what PAI read in one of the user's accounts, and only then."""

from __future__ import annotations

import pytest

from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import Task, TaskStatus
from pai.tasks.private_data import EXPLORED_KEY, FILES_REASON, REASON, search_reason
from pai.tasks.store import TaskStore


def _task(capability: str, *, tainted: bool = False, session: str | None = "s1", **more: object) -> Task:
    metadata = {TAINTED_INPUTS_KEY: ["stage_results"]} if tainted else {}
    fields = {
        "name": capability,
        "capability": capability,
        "user_id": "ana",
        "session_id": session,
        "metadata": metadata,
    }
    return Task.model_validate(fields | more)


async def _reason(search: Task, *earlier: Task, by_agent: bool = False) -> str | None:
    store = TaskStore()
    for task in (*earlier, search):
        await store.create(task)
    return await search_reason(search, store, by_agent=by_agent, private=lambda cap: cap.startswith("gmail."))


MAIL = {"status": TaskStatus.COMPLETED}


@pytest.mark.parametrize("capability", ["web.search", "web.search_news", "research.search_papers"])
async def test_a_search_planned_after_reading_mail_asks(capability: str) -> None:
    assert await _reason(_task(capability, tainted=True), _task("gmail.get_thread", **MAIL)) == REASON


async def test_every_search_of_an_agent_that_read_mail_asks() -> None:
    assert await _reason(_task("web.search"), _task("gmail.get_thread", **MAIL), by_agent=True) == REASON


async def test_a_search_that_cannot_carry_the_mail_does_not_ask() -> None:
    mail = _task("gmail.get_thread", **MAIL)
    assert await _reason(_task("web.search"), mail) is None, "it was written before the mail was read"
    assert await _reason(_task("web.search", tainted=True), _task("files.read", **MAIL)) is None
    assert await _reason(_task("web.search", tainted=True), _task("gmail.get_thread")) is None, "not read yet"
    assert await _reason(_task("web.search", tainted=True), _task("gmail.get_thread", session="s2", **MAIL)) is None
    assert await _reason(_task("notes.create", tainted=True), mail) is None


async def test_somebody_elses_reading_does_not_count() -> None:
    other = _task("gmail.get_thread", **MAIL, user_id="ben")
    assert await _reason(_task("web.search", tainted=True), other) is None


async def test_a_search_chosen_while_looking_around_asks_after_a_file_was_read() -> None:
    search = _task("web.search", metadata={TAINTED_INPUTS_KEY: ["explore"], EXPLORED_KEY: True})
    assert await _reason(search, _task("files.read", **MAIL)) == FILES_REASON
    assert await _reason(search, _task("files.list", **MAIL)) is None, "names only, no contents"
    assert await _reason(search, _task("gmail.get_thread", **MAIL)) == REASON

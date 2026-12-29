"""The per-user event log forgets one chat, and only that chat."""

from pai.event_bus.task_log import InMemoryTaskEventLog


async def test_forgetting_a_chat_leaves_other_chats_and_users() -> None:
    log = InMemoryTaskEventLog()
    await log.append("a", "task.created", {"session_id": "s1"})
    await log.append("a", "task.created", {"session_id": "s2"})
    await log.append("a", "task.started", {"request_id": "r1"})
    await log.append("a", "task.started", {"task_id": "t1"})
    await log.append("b", "task.created", {"session_id": "s1"})

    assert await log.forget("a", "s1", {"r1", "t1"}) == 3
    assert [e.data for e in log._users["a"].events] == [{"session_id": "s2"}]
    assert (await log.replay("a", 0)).gap  # a client that would step over the hole is told to load everything again
    assert len((await log.replay("b", 0)).events) == 1
    assert await log.append("a", "task.created", {}) == 5  # numbers are never used twice
    assert await log.forget("nobody", "s1", set()) == 0

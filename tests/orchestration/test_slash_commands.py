"""Slash commands: parsing, routing, formatting, and that nothing here can reach the LLM or a risky capability."""
from datetime import datetime, timezone

import pytest

from pai.orchestration import slash_commands as sc


@pytest.mark.parametrize("text", ["hello", "what devices do I have", "/home/me/file.txt", "/etc/passwd", "// x", "/ devices", ""])
def test_not_commands(text):
    assert sc.parse(text) is None


def test_parse_known_alias_args_and_case():
    p = sc.parse("  /Devices   online ")
    assert p.command.name == "devices" and p.args == "online"
    assert sc.parse("/reminders").command.name == "schedules"
    assert sc.parse("/help").command.name == "help"


def test_unknown_command_is_recognised_not_guessed():
    p = sc.parse("/devcies")
    assert p is not None and p.command is None


def test_commands_may_only_call_read_only_capabilities():
    with pytest.raises(ValueError):
        sc.SlashCommand("bad", "x", "/bad", capability="shell.exec")
    assert all(c.capability in sc.ALLOWED for c in sc.COMMANDS if c.capability)


@pytest.mark.asyncio
async def test_run_devices_calls_one_capability_and_formats():
    calls = []

    async def execute_action(**kw):
        calls.append(kw)
        return {"result": {"devices": [
            {"name": "Pixel", "online": True, "platform": "android", "os_version": "14", "last_seen": None},
            {"name": "Old *laptop*", "online": False, "platform": "linux", "os_version": None, "last_seen": None}],
            "online": 1, "total": 2}}

    reply, status = await sc.run(sc.parse("/devices online"), execute_action=execute_action, user_id="u",
                                 session_id="s", source_device_id="d", request_id="r")
    assert status == "completed"
    assert calls == [dict(user_id="u", capability="device.list", params={"online_only": True},
                          session_id="s", source_device_id="d", request_id="r")]
    assert "1 online of 2" in reply and "**Pixel**" in reply
    assert "Old \\*laptop\\*" in reply            # user-controlled names cannot add markdown


@pytest.mark.asyncio
async def test_run_unwraps_builtin_executor_envelope():
    async def execute_action(**kw):
        return {"result": {"status": "success", "capability": "task.list", "output": {"tasks": []}}}
    reply, status = await sc.run(sc.parse("/tasks"), execute_action=execute_action, user_id="u",
                                 session_id="s", source_device_id=None, request_id="r")
    assert (reply, status) == ("You have no tasks yet.", "completed")


@pytest.mark.asyncio
async def test_failures_and_bad_usage_answer_instead_of_raising():
    async def boom(**kw):
        raise PermissionError("Authorization denied: nope")

    async def never(**kw):
        raise AssertionError("must not be called")

    r, s = await sc.run(sc.parse("/devices"), execute_action=boom, user_id="u", session_id="s", source_device_id=None, request_id="r")
    assert s == "failed" and "Not allowed" in r
    r, s = await sc.run(sc.parse("/devices banana"), execute_action=never, user_id="u", session_id="s", source_device_id=None, request_id="r")
    assert s == "failed" and r.startswith("Usage")
    r, s = await sc.run(sc.parse("/nope"), execute_action=never, user_id="u", session_id="s", source_device_id=None, request_id="r")
    assert s == "failed" and "no `/nope` command" in r


@pytest.mark.asyncio
async def test_help_and_time_are_local():
    async def never(**kw):
        raise AssertionError("local commands must not call a capability")

    r, s = await sc.run(sc.parse("/help"), execute_action=never, user_id="u", session_id="s", source_device_id=None, request_id="r")
    assert s == "completed" and "/devices" in r and "/time" in r
    r, s = await sc.run(sc.parse("/time Asia/Tokyo"), execute_action=never, user_id="u", session_id="s", source_device_id=None, request_id="r")
    assert s == "completed" and "Asia/Tokyo" in r
    r, s = await sc.run(sc.parse("/time Mars/Base"), execute_action=never, user_id="u", session_id="s", source_device_id=None, request_id="r")
    assert s == "failed" and "Unknown time zone" in r


def test_ago():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert sc._ago("2026-01-01T11:00:00+00:00", now) == "1h ago"
    assert sc._ago(None) == "never"


def test_tasks_hides_its_own_running_task_and_tidies_titles():
    out = {"tasks": [
        {"status": "running", "capability": "task.list", "title": "execute_task.list", "created_at": None},
        {"status": "completed", "capability": "device.list", "title": "execute_device.list", "created_at": None},
        {"status": "failed", "capability": "x", "title": "Water plants", "created_at": None}]}
    text = sc.format_tasks(out)
    assert "Tasks** (2)" in text and "task.list" not in text
    assert "device.list" in text and "Water plants" in text and "execute_" not in text

"""Slash commands: parsing, routing, formatting, and that nothing here can reach the LLM or a risky capability."""

from datetime import UTC, datetime
from types import SimpleNamespace as NS

import pytest

from pai.orchestration import slash_commands as sc


@pytest.mark.parametrize(
    "text", ["hello", "what devices do I have", "/home/me/file.txt", "/etc/passwd", "// x", "/ devices", ""]
)
def test_not_commands(text):
    assert sc.parse(text) is None


def test_parse_known_alias_args_and_case():
    p = sc.parse("  /Devices   online ")
    assert p.command.name == "devices" and p.args == "online"
    assert sc.parse("/reminders").command.name == "schedules"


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
        return {
            "result": {
                "devices": [
                    {"name": "Pixel", "online": True, "platform": "android", "os_version": "14", "last_seen": None},
                    {
                        "name": "Old *laptop*",
                        "online": False,
                        "platform": "linux",
                        "os_version": None,
                        "last_seen": None,
                    },
                ],
                "online": 1,
                "total": 2,
            }
        }

    reply, status = await sc.run(
        sc.parse("/devices online"),
        execute_action=execute_action,
        user_id="u",
        session_id="s",
        source_device_id="d",
        request_id="r",
    )
    assert status == "completed"
    assert calls == [
        dict(
            user_id="u",
            capability="device.list",
            params={"online_only": True},
            session_id="s",
            source_device_id="d",
            request_id="r",
        )
    ]
    assert "1 online of 2" in reply and "**Pixel**" in reply
    assert "Old \\*laptop\\*" in reply  # user-controlled names cannot add markdown


@pytest.mark.asyncio
async def test_run_unwraps_builtin_executor_envelope():
    async def execute_action(**kw):
        return {"result": {"status": "success", "capability": "task.list", "output": {"tasks": []}}}

    reply, status = await sc.run(
        sc.parse("/tasks"),
        execute_action=execute_action,
        user_id="u",
        session_id="s",
        source_device_id=None,
        request_id="r",
    )
    assert (reply, status) == ("You have no tasks yet.", "completed")


@pytest.mark.asyncio
async def test_failures_and_bad_usage_answer_instead_of_raising():
    async def boom(**kw):
        raise PermissionError("Authorization denied: nope")

    async def never(**kw):
        raise AssertionError("must not be called")

    r, s = await sc.run(
        sc.parse("/devices"), execute_action=boom, user_id="u", session_id="s", source_device_id=None, request_id="r"
    )
    assert s == "failed" and "Not allowed" in r
    r, s = await sc.run(
        sc.parse("/devices banana"),
        execute_action=never,
        user_id="u",
        session_id="s",
        source_device_id=None,
        request_id="r",
    )
    assert s == "failed" and r.startswith("Usage")
    r, s = await sc.run(
        sc.parse("/nope"), execute_action=never, user_id="u", session_id="s", source_device_id=None, request_id="r"
    )
    assert s == "failed" and "no `/nope` command" in r


async def _run(msg, result=None, *, raises=None):
    seen = []

    async def execute_action(**kw):
        seen.append(kw)
        if raises:
            raise raises
        return {"result": result}

    reply, status = await sc.run(
        sc.parse(msg), execute_action=execute_action, user_id="u", session_id="s", source_device_id="d", request_id="r"
    )
    return reply, status, seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "msg,capability,params",
    [
        ("/plugins", "plugin.list", {}),
        ("/plugins cam", "plugin.list", {"plugin": "cam"}),
        ("/plugins device My Phone", "plugin.list", {"device": "My Phone"}),
        ("/capabilities photo", "capability.list", {"query": "photo"}),
        ("/can", "capability.list", {}),
        ("/activity 5", "account.activity", {"limit": 5}),
        ("/usage", "usage.get", {}),
        ("/usage server", "usage.get", {"scope": "server"}),
        ("/memory my trip", "memory.search", {"query": "my trip"}),
        ("/docs flood cover", "document.search", {"query": "flood cover"}),
        ("/calc 5 km to miles", "calc.eval", {"expression": "5 km to miles"}),
        ("/time", "time.now", {}),
        ("/time Asia/Tokyo", "time.now", {"timezone": "Asia/Tokyo"}),
        (
            "/time 3:00 pm Europe/London to Asia/Tokyo",
            "time.convert",
            {"time": "3:00 pm", "from_timezone": "Europe/London", "to_timezone": "Asia/Tokyo"},
        ),
    ],
)
async def test_each_command_calls_the_right_capability(msg, capability, params):
    _, status, seen = await _run(msg, {})
    assert status == "completed"
    assert [(c["capability"], c["params"]) for c in seen] == [(capability, params)]


@pytest.mark.asyncio
@pytest.mark.parametrize("msg", ["/memory", "/docs", "/calc", "/activity x", "/activity 999", "/time a b c"])
async def test_missing_or_bad_arguments_never_reach_a_capability(msg):
    reply, status, seen = await _run(msg, {})
    assert status == "failed" and reply.startswith("Usage") and seen == []


@pytest.mark.asyncio
async def test_executor_errors_are_shown_plainly():
    r, s, _ = await _run(
        "/calc 1/0",
        {"status": "failed", "capability": "calc.eval", "error": "ValueError: division by zero"},
        raises=RuntimeError("ValueError: division by zero"),
    )
    assert s == "failed" and r == "`/calc` failed: division by zero"
    r, s, _ = await _run(
        "/usage", raises=RuntimeError("PermissionError: usage is server-wide, so only an admin can see it")
    )
    assert s == "failed" and r == "Not allowed: usage is server-wide, so only an admin can see it"


def test_formatters():
    assert "1 online of 1" in sc.format_devices({"devices": [{"name": "A", "online": True}], "online": 1, "total": 1})
    p = sc.format_plugins(
        {
            "plugins": [
                {
                    "id": "camera",
                    "name": "Camera",
                    "version": "1.0.0",
                    "enabled": True,
                    "installed_on": [{"device": "Pixel", "enabled_on_device": False}],
                },
                {"id": "files", "name": "Files", "version": "1", "enabled": False, "installed_on": []},
            ]
        }
    )
    assert "Camera** v1\\.0\\.0" not in p and "installed on Pixel (off)" in p and "not installed on any device" in p
    many = {"capabilities": [{"id": f"x.{i}", "description": "d"} for i in range(70)]}
    assert "and 10 more" in sc.format_capabilities(many)
    assert "p.3" in sc.format_docs({"results": [{"file": "a.pdf", "page": 3, "excerpt": "flood  cover\nyes"}]})
    assert "flood cover yes" in sc.format_docs(
        {"results": [{"file": "a.pdf", "page": 3, "excerpt": "flood  cover\nyes"}]}
    )
    assert (
        sc.format_calc({"expression": "5 km to miles", "result": 3.1, "unit": "miles"})
        == "`5 km to miles` = **3.1** miles"
    )
    server = sc.format_usage({"scope": "server", "total": {"calls": 1}, "credits": {"remaining_usd": 4.2}})
    assert "whole server" in server and "$4.2000" in server
    mine = sc.format_usage(
        {
            "scope": "you",
            "used_usd": 1.0,
            "limit_usd": 4.0,
            "percent": 25.0,
            "remaining_usd": 3.0,
            "calls": 3,
            "tokens": 900,
            "period_end": 1767225600,
            "exceeded": False,
        }
    )
    assert "$1.0000 of $4.0000 (25.0%)" in mine and "$3.0000 left" in mine and "Resets on 01 January 2026" in mine
    assert "reached your limit" not in mine
    assert "no limit is set" in sc.format_usage(
        {"scope": "you", "used_usd": 0.5, "limit_usd": None, "calls": 1, "tokens": 1}
    )
    assert "reached your limit" in sc.format_usage(
        {
            "scope": "you",
            "used_usd": 4.0,
            "limit_usd": 4.0,
            "percent": 100.0,
            "remaining_usd": 0.0,
            "exceeded": True,
            "calls": 1,
            "tokens": 1,
        }
    )
    assert "don't have anything saved" in sc.format_memory({"query": "x", "results": []})
    conv = sc.format_time(
        {
            "from": {"display": "Thursday 01 January 2026, 15:00", "timezone": "Europe/London"},
            "to": {"display": "Friday 02 January 2026, 00:00", "timezone": "Asia/Tokyo"},
        }
    )
    assert "15:00" in conv and "00:00" in conv


def test_ago():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert sc._ago("2026-01-01T11:00:00+00:00", now) == "1h ago"
    assert sc._ago(None) == "never"


def test_tasks_hides_its_own_running_task_and_tidies_titles():
    out = {
        "tasks": [
            {"status": "running", "capability": "task.list", "title": "execute_task.list", "created_at": None},
            {"status": "completed", "capability": "device.list", "title": "execute_device.list", "created_at": None},
            {"status": "failed", "capability": "x", "title": "Water plants", "created_at": None},
        ]
    }
    text = sc.format_tasks(out)
    assert "Tasks** (2)" in text and "task.list" not in text
    assert "device.list" in text and "Water plants" in text and "execute_" not in text


# ---------------------------------------------------------------- one registry, no shadowing

from pai.orchestration.commands import default_command_registry


def _registry():
    reg = default_command_registry()
    sc.register_all(reg)
    return reg


def test_existing_commands_survive_and_ours_are_added():
    reg = _registry()
    names = {c.name for c in reg.list_commands()}
    assert {"help", "new", "clear", "status", "sessions", "exit"} <= names  # the ones that were there before
    assert {c.name for c in sc.COMMANDS} <= names
    for text in ("/clear", "/status", "/sessions", "/exit", "/new foo", "/help", "/devices online", "/can"):
        assert reg.resolve(text) is not None, text


def test_no_name_or_alias_is_claimed_twice():
    seen = {}
    for cmd in [*default_command_registry().list_commands(), *(sc.CapabilityCommand(c) for c in sc.COMMANDS)]:
        for key in (cmd.name, *cmd.aliases):
            assert key not in seen, f"/{key} is claimed by both {seen[key]} and {cmd.name}"
            seen[key] = cmd.name


def test_apostrophes_do_not_turn_a_command_into_a_model_request():
    reg = _registry()
    assert reg.is_command("/memory what's my plan") is True
    cmd, args = reg.resolve("/memory what's my plan")
    assert cmd.name == "memory" and " ".join(args) == "what's my plan"
    assert reg.is_command("/home/me/file.txt") is False or reg.resolve("/home/me/file.txt") is None


@pytest.mark.asyncio
async def test_registry_command_runs_through_execute_action():
    reg = _registry()
    seen = []

    async def execute_action(**kw):
        seen.append(kw)
        return {"result": {"devices": [], "online": 0, "total": 0}}

    orch = NS(execute_action=execute_action)
    ctx = NS(user_id="u1", session_id="s1", source_device_id="d1", request_id="r1")
    cmd, args = reg.resolve("/devices online")
    res = await cmd.execute(args, context=ctx, orchestrator=orch)
    assert res.status == "completed" and "No devices" in res.message
    assert (
        seen[0]["capability"] == "device.list"
        and seen[0]["params"] == {"online_only": True}
        and seen[0]["user_id"] == "u1"
    )

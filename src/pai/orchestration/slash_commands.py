"""Slash commands: ``/devices``, ``/tasks``, ``/schedules``, ``/time``, ``/help``.

A message that starts with ``/<name>`` is answered directly: no fast-route classifier, no planner, no LLM call.
Each command maps to ONE built-in capability and runs through ``orchestrator.execute_action``, so authorization,
risk, consent and audit are exactly what they are for a planned action. The reply is formatted here, by code,
so it is instant, free and cannot be steered by anything the capability returned.

Rules:
* Text chat only. Voice never reaches this (a spoken "slash" is not a command).
* A command can only call a capability from ``ALLOWED`` (read-only, LOW risk); adding a command that
  writes needs a conscious edit here and a consent review.
* An unknown ``/name`` gets a "no such command" answer, not a guess by the model.
* Paths such as ``/home/me/file`` are not commands (the name must be followed by a space or end the message).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_COMMAND_RE = re.compile(r"^/(?P<name>[A-Za-z][A-Za-z0-9_-]{0,31})(?:\s+(?P<args>.*))?$", re.S)

# The only capabilities a slash command may invoke.
ALLOWED = frozenset({"device.list", "task.list", "schedule.list"})


class CommandError(Exception):
    """A usage problem the user can fix; the message is shown to them as is."""


@dataclass(frozen=True)
class SlashCommand:
    name: str
    summary: str
    usage: str
    capability: Optional[str] = None            # None: answered locally (no capability call)
    build_params: Callable[[str], Dict[str, Any]] = lambda args: {}
    format: Callable[[Dict[str, Any]], str] = lambda out: ""
    aliases: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.capability is not None and self.capability not in ALLOWED:
            raise ValueError(f"/{self.name}: {self.capability} is not allowed for slash commands")


@dataclass(frozen=True)
class Parsed:
    command: Optional[SlashCommand]              # None: unknown name
    name: str
    args: str


# ---------------------------------------------------------------- formatting (pure)

def _ago(iso: Optional[str], now: Optional[datetime] = None) -> str:
    if not iso:
        return "never"
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return "unknown"
    now = now or datetime.now(t.tzinfo)
    s = max(0, int((now - t).total_seconds()))
    for limit, unit, div in ((60, "s", 1), (3600, "m", 60), (86400, "h", 3600)):
        if s < limit:
            return f"{s // div}{unit} ago" if unit != "s" or s >= 5 else "just now"
    return f"{s // 86400}d ago"


def _md(text: Any) -> str:
    """Keep user-controlled text (device and task names) from adding markdown/links of its own."""
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", str(text if text is not None else ""))


def format_devices(out: Dict[str, Any]) -> str:
    devices = out.get("devices") or []
    if not devices:
        return "No devices are signed in to your account yet. Sign in from the PAI app or run the device agent."
    lines = [f"**Devices**: {out.get('online', 0)} online of {out.get('total', len(devices))}", ""]
    for d in devices:
        bits = [str(d.get("platform") or "").title(), d.get("os_version")]
        state = "online" if d.get("online") else f"offline, seen {_ago(d.get('last_seen'))}"
        lines.append(f"- **{_md(d.get('name') or 'Unnamed device')}**: {' '.join(b for b in bits if b)} · {state}")
    return "\n".join(lines)


def format_tasks(out: Dict[str, Any]) -> str:
    # Running this command is itself a task: do not list it as "running" in its own answer.
    tasks = [t for t in (out.get("tasks") or []) if not (t.get("capability") == "task.list" and t.get("status") == "running")]
    if not tasks:
        return "You have no tasks yet."
    lines = [f"**Tasks** ({len(tasks)})", ""]
    for t in tasks:
        title = t.get("title") or ""
        if not title or title.startswith("execute_"):
            title = t.get("capability") or title or t.get("id")
        lines.append(f"- `{t.get('status')}` {_md(title)} · {_ago(t.get('created_at'))}")
    return "\n".join(lines)


def format_schedules(out: Dict[str, Any]) -> str:
    rows = out.get("schedules") or []
    if not rows:
        return "You have no schedules or reminders."
    lines = [f"**Schedules** ({len(rows)})", ""]
    for r in rows:
        nxt = f"next {r['next_fire_at']}" if r.get("next_fire_at") else "no next run"
        lines.append(f"- {_md(r.get('title') or r.get('id'))} · {r.get('kind')} · "
                     f"{'on' if r.get('enabled') else 'paused'} · {nxt}")
    return "\n".join(lines)


# ---------------------------------------------------------------- params

def _devices_params(args: str) -> Dict[str, Any]:
    a = args.strip().lower()
    if a in ("", "all"):
        return {}
    if a in ("online", "on"):
        return {"online_only": True}
    raise CommandError("Usage: `/devices` or `/devices online`")


def _tasks_params(args: str) -> Dict[str, Any]:
    a = args.strip().lower()
    if not a:
        return {"limit": 10}
    if a.isdigit() and 0 < int(a) <= 50:
        return {"limit": int(a)}
    if re.fullmatch(r"[a-z_]{3,20}", a):
        return {"status": a, "limit": 20}
    raise CommandError("Usage: `/tasks`, `/tasks 25` or `/tasks failed`")


# ---------------------------------------------------------------- local commands

def local_time(args: str, now: Optional[datetime] = None) -> str:
    zone = args.strip()
    if not zone:
        t = (now or datetime.now().astimezone())
        return f"It is **{t.strftime('%A %d %B %Y, %H:%M')}** ({t.tzname()})."
    try:
        t = datetime.now(ZoneInfo(zone)) if now is None else now.astimezone(ZoneInfo(zone))
    except (ZoneInfoNotFoundError, ValueError):
        raise CommandError("Unknown time zone. Use a name such as `/time Asia/Tokyo` or `/time Europe/Paris`.")
    return f"In **{_md(zone)}** it is **{t.strftime('%A %d %B %Y, %H:%M')}** ({t.tzname()})."


COMMANDS: List[SlashCommand] = [
    SlashCommand("devices", "Devices signed in to your account", "/devices [online]", "device.list",
                 _devices_params, format_devices, aliases=("device",)),
    SlashCommand("tasks", "Your recent tasks", "/tasks [count|status]", "task.list",
                 _tasks_params, format_tasks, aliases=("task",)),
    SlashCommand("schedules", "Your reminders and schedules", "/schedules", "schedule.list",
                 lambda a: {}, format_schedules, aliases=("schedule", "reminders")),
    SlashCommand("time", "Current time, optionally in another zone", "/time [Area/City]"),
    SlashCommand("help", "List the slash commands", "/help"),
]
_BY_NAME: Dict[str, SlashCommand] = {}
for _c in COMMANDS:
    for _n in (_c.name, *_c.aliases):
        _BY_NAME[_n] = _c


def describe() -> List[Dict[str, str]]:
    """What the clients show in their ``/`` menu."""
    return [{"name": c.name, "usage": c.usage, "summary": c.summary} for c in COMMANDS]


def parse(message: str) -> Optional[Parsed]:
    """``None`` when the message is not a slash command (it goes to the normal path)."""
    m = _COMMAND_RE.match((message or "").strip())
    if not m:
        return None
    name = m.group("name").lower()
    return Parsed(command=_BY_NAME.get(name), name=name, args=(m.group("args") or "").strip())


def help_text() -> str:
    lines = ["**Slash commands** (instant, no AI call)", ""]
    lines += [f"- `{c.usage}`: {c.summary}" for c in COMMANDS]
    lines += ["", "Anything else you type is sent to PAI as a request."]
    return "\n".join(lines)


def _unknown(name: str) -> str:
    near = [c.name for c in COMMANDS if c.name.startswith(name[:2])]
    hint = f" Did you mean {', '.join('`/' + n + '`' for n in near)}?" if near else ""
    return f"There is no `/{_md(name)}` command.{hint} Type `/help` to see the list."


# ---------------------------------------------------------------- execution

Executor = Callable[..., Awaitable[Dict[str, Any]]]


def _unwrap(out: Dict[str, Any]) -> Dict[str, Any]:
    """execute_action returns {"result": <TaskResult>|dict, ...}; get the capability's own output."""
    res = out.get("result")
    if hasattr(res, "success") and hasattr(res, "output"):
        if not res.success:
            raise RuntimeError(str(getattr(res, "error", None) or "the action failed"))
        res = res.output
    if isinstance(res, dict) and "output" in res and "status" in res and "capability" in res:
        if res.get("status") != "success":
            raise RuntimeError(str(res.get("error") or "the action failed"))
        res = res["output"]
    return res if isinstance(res, dict) else {}


async def run(parsed: Parsed, *, execute_action: Executor, user_id: str, session_id: str,
              source_device_id: Optional[str], request_id: str) -> Tuple[str, str]:
    """Return ``(reply_markdown, status)`` with status ``completed`` or ``failed``. Never raises for user errors."""
    cmd = parsed.command
    if cmd is None:
        return _unknown(parsed.name), "failed"
    try:
        if cmd.name == "help":
            return help_text(), "completed"
        if cmd.name == "time":
            return local_time(parsed.args), "completed"
        params = cmd.build_params(parsed.args)
        out = await execute_action(user_id=user_id, capability=cmd.capability, params=params,
                                   session_id=session_id, source_device_id=source_device_id,
                                   request_id=request_id)
        return cmd.format(_unwrap(out)), "completed"
    except CommandError as exc:
        return str(exc), "failed"
    except PermissionError as exc:
        return f"Not allowed: {exc}", "failed"
    except Exception as exc:  # noqa: BLE001 - a command must answer, not 500
        return f"`/{cmd.name}` failed: {exc}", "failed"

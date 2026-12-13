"""Slash commands that show the user their own data: ``/devices``, ``/tasks``, ``/plugins``, ``/calc`` ...

They are registered in the orchestrator's command registry (``pai.orchestration.commands``, next to
``/help`` ``/new`` ``/clear`` ``/status`` ``/sessions`` ``/exit``), so there is ONE slash-command system.
A message that starts with ``/<name>`` is answered directly: no fast-route classifier, no planner, no LLM call.
Each command maps to ONE built-in capability and runs through ``orchestrator.execute_action``, so authorization,
risk, consent and audit are exactly what they are for a planned action. The reply is formatted here, by code,
so it is instant, free and cannot be steered by anything the capability returned.

Rules:
* Text chat only. Voice never reaches this (a spoken "slash" is not a command).
* A command can only call a capability from ``ALLOWED`` (read-only: it shows the user their own data);
  adding a command that writes needs a conscious edit here and a consent review.
* An unknown ``/name`` gets a "no such command" answer, not a guess by the model.
* Paths such as ``/home/me/file`` are not commands (the name must be followed by a space or end the message).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pai.orchestration.commands import ChatCommand, CommandRegistry, CommandResult

_COMMAND_RE = re.compile(r"^/(?P<name>[A-Za-z][A-Za-z0-9_-]{0,31})(?:\s+(?P<args>.*))?$", re.S)

# The only capabilities a slash command may invoke.
ALLOWED = frozenset(
    {
        "device.list",
        "task.list",
        "schedule.list",
        "plugin.list",
        "capability.list",
        "account.activity",
        "usage.get",
        "memory.search",
        "document.search",
        "calc.eval",
        "time.now",
        "time.convert",
        "request.diagnose",
    }
)


class CommandError(Exception):
    """A usage problem the user can fix; the message is shown to them as is."""


@dataclass(frozen=True)
class SlashCommand:
    name: str
    summary: str
    usage: str
    capability: str | None = None  # None: answered locally, or chosen per call by ``route``
    build_params: Callable[[str], dict[str, Any]] = lambda args: {}
    format: Callable[[dict[str, Any]], str] = lambda out: ""
    aliases: tuple[str, ...] = ()
    route: Callable[[str], tuple[str, dict[str, Any]]] | None = None  # args -> (capability, params)

    def __post_init__(self) -> None:
        if self.capability is not None and self.capability not in ALLOWED:
            raise ValueError(f"/{self.name}: {self.capability} is not allowed for slash commands")


@dataclass(frozen=True)
class Parsed:
    command: SlashCommand | None  # None: unknown name
    name: str
    args: str


# ---------------------------------------------------------------- formatting (pure)


def _ago(iso: str | None, now: datetime | None = None) -> str:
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
            return f"{s // div}{unit} ago" if unit != "s" or s >= _JUST_NOW_SECONDS else "just now"
    return f"{s // 86400}d ago"


def _md(text: Any) -> str:
    """Keep user-controlled text (device and task names) from adding markdown/links of its own."""
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", str(text if text is not None else ""))


def format_devices(out: dict[str, Any]) -> str:
    devices = out.get("devices") or []
    if not devices:
        return "No devices are signed in to your account yet. Sign in from the PAI app or run the device agent."
    lines = [f"**Devices**: {out.get('online', 0)} online of {out.get('total', len(devices))}", ""]
    for d in devices:
        bits = [str(d.get("platform") or "").title(), d.get("os_version")]
        state = "online" if d.get("online") else f"offline, seen {_ago(d.get('last_seen'))}"
        lines.append(f"- **{_md(d.get('name') or 'Unnamed device')}**: {' '.join(b for b in bits if b)} · {state}")
    return "\n".join(lines)


def format_tasks(out: dict[str, Any]) -> str:
    # Running this command is itself a task: do not list it as "running" in its own answer.
    tasks = [
        t for t in (out.get("tasks") or []) if not (t.get("capability") == "task.list" and t.get("status") == "running")
    ]
    if not tasks:
        return "You have no tasks yet."
    lines = [f"**Tasks** ({len(tasks)})", ""]
    for t in tasks:
        title = t.get("title") or ""
        if not title or title.startswith("execute_"):
            title = t.get("capability") or title or t.get("id")
        lines.append(f"- `{t.get('status')}` {_md(title)} · {_ago(t.get('created_at'))}")
    return "\n".join(lines)


def format_schedules(out: dict[str, Any]) -> str:
    rows = out.get("schedules") or []
    if not rows:
        return "You have no schedules or reminders."
    lines = [f"**Schedules** ({len(rows)})", ""]
    for r in rows:
        nxt = f"next {r['next_fire_at']}" if r.get("next_fire_at") else "no next run"
        lines.append(
            f"- {_md(r.get('title') or r.get('id'))} · {r.get('kind')} · "
            f"{'on' if r.get('enabled') else 'paused'} · {nxt}"
        )
    return "\n".join(lines)


def format_plugins(out: dict[str, Any]) -> str:
    plugins = out.get("plugins") or []
    if not plugins:
        return "No plugins match."
    lines = [f"**Plugins** ({len(plugins)})", ""]
    for p in plugins:
        where = ", ".join(
            f"{_md(i['device'])}{'' if i.get('enabled_on_device') else ' (off)'}" for i in p.get("installed_on") or []
        )
        state = "on" if p.get("enabled") else "off"
        lines.append(
            f"- **{_md(p.get('name') or p.get('id'))}** v{_md(p.get('version'))}: {state}"
            + (f" · installed on {where}" if where else " · not installed on any device")
        )
    return "\n".join(lines)


_CAP_LINES = 60
_JUST_NOW_SECONDS = 5  # "3s ago" starts here; below it reads "just now"
_MAX_ACTIVITY_LIMIT = 50


def format_capabilities(out: dict[str, Any]) -> str:
    rows = out.get("capabilities") or []
    if not rows:
        return "Nothing matches. Try `/capabilities` without a word."
    lines = [f"**What I can do** ({len(rows)} actions)", ""]
    lines += [f"- `{r['id']}`: {_md(r.get('description'))}" for r in rows[:_CAP_LINES]]
    if len(rows) > _CAP_LINES:
        lines.append(f"- …and {len(rows) - _CAP_LINES} more. Use `/capabilities <word>` to narrow it down.")
    return "\n".join(lines)


def format_activity(out: dict[str, Any]) -> str:
    ops = out.get("operations") or []
    if not ops:
        return "No recent plugin installs or removals."
    lines = [f"**Recent activity** ({len(ops)})", ""]
    for o in ops:
        tail = f" · {_md((o.get('error') or {}).get('message'))}" if o.get("error") else ""
        lines.append(
            f"- `{o.get('status')}` {o.get('kind')} **{_md(o.get('plugin_id'))}** on "
            f"{_md(o.get('device') or 'a device')} · {_ago(o.get('created_at'))}{tail}"
        )
    return "\n".join(lines)


def _money(v: Any) -> str:
    return "unknown" if v is None else f"${float(v):.4f}"


def format_usage(out: dict[str, Any]) -> str:
    if out.get("scope") == "server":
        t, cr = out.get("total") or {}, out.get("credits") or {}
        lines = [
            "**LLM usage** (whole server)",
            "",
            f"- Calls: {t.get('calls', 0)} · tokens: {t.get('total_tokens', 0)} · cost: {_money(t.get('cost_usd'))}",
        ]
        if cr.get("remaining_usd") is not None:
            lines.append(f"- Credits left: {_money(cr.get('remaining_usd'))}")
        for route, r in sorted((out.get("by_route") or {}).items()):
            lines.append(f"- {_md(route)}: {r.get('calls', 0)} calls · {_money(r.get('cost_usd'))}")
        return "\n".join(lines)
    if not out.get("tracked", True):
        return "Usage tracking is switched off on this server."
    lines = ["**Your usage this month**", ""]
    if out.get("limit_usd") is None:
        lines.append(f"- Spent: {_money(out.get('used_usd'))} · no limit is set")
    else:
        lines.append(
            f"- Spent: {_money(out.get('used_usd'))} of {_money(out.get('limit_usd'))} "
            f"({out.get('percent', 0)}%) · {_money(out.get('remaining_usd'))} left"
        )
    lines.append(f"- {out.get('calls', 0)} calls · {out.get('tokens', 0)} tokens")
    if out.get("period_end"):
        lines.append(f"- Resets on {datetime.fromtimestamp(out['period_end'], tz=UTC):%d %B %Y} (UTC)")
    if out.get("exceeded"):
        lines += [
            "",
            "**You have reached your limit.** Questions to PAI are paused until it resets or an admin raises it; "
            "slash commands like this one still work.",
        ]
    return "\n".join(lines)


def format_why(out: dict[str, Any]) -> str:
    if not out.get("found"):
        return "I don't see a recent request of yours that failed."
    head = "**Why this failed**" + (f" — *{_md(out.get('goal'))}*" if out.get("goal") else "")
    if out.get("unknown") or not out.get("cause"):
        lines = [head, "", "I can't tell from what was recorded why it failed."]
        lines += [f"- {_md(e)}" for e in out.get("evidence") or []]
        lines += ["", f"Request id: `{out.get('trace_id')}` (an admin can look at the full record)."]
        return "\n".join(lines)
    cause = out["cause"]
    lines = [head, "", _md(cause.get("message"))]
    proposals = out.get("proposals") or []
    if proposals:
        lines += ["", "**What you can do** (nothing is changed for you):"]
        for p in proposals:
            lines.append(
                f"- **{_md(p.get('title'))}** — {_md(' '.join(p.get('steps') or []))} _({_md(p.get('where'))})_"
            )
            if p.get("needs"):
                lines.append(f"  - Needs: {_md(p['needs'])}")
    elif cause.get("hint"):
        lines.append(f"**What to do:** {_md(cause['hint'])}")
    lines += ["", "Evidence:"] + [f"- {_md(e)}" for e in out.get("evidence") or []]
    lines += ["", f"Confidence: {out.get('confidence')} · request `{out.get('trace_id')}`"]
    return "\n".join(lines)


def format_memory(out: dict[str, Any]) -> str:
    rows = out.get("results") or []
    if not rows:
        return f"I don't have anything saved about **{_md(out.get('query'))}**."
    lines = [f"**Memory** matching *{_md(out.get('query'))}* ({len(rows)})", ""]
    lines += [f"- {r.get('kind')}: {_md(str(r.get('text'))[:300])}" for r in rows]
    return "\n".join(lines)


def format_docs(out: dict[str, Any]) -> str:
    rows = out.get("results") or []
    if not rows:
        return out.get("message") or "Nothing found in your indexed documents."
    lines = [f"**Documents** ({len(rows)})", ""]
    for r in rows:
        page = f" p.{r['page']}" if r.get("page") else ""
        lines.append(f"- **{_md(r.get('file'))}**{page}: {_md(' '.join(str(r.get('excerpt', '')).split())[:240])}")
    return "\n".join(lines)


def format_calc(out: dict[str, Any]) -> str:
    unit = f" {_md(out['unit'])}" if out.get("unit") else ""
    return f"`{out.get('expression')}` = **{out.get('result')}**{unit}"


def format_time(out: dict[str, Any]) -> str:
    if "from" in out:  # time.convert
        a, b = out["from"], out["to"]
        return (
            f"**{a['display'][-5:]}** in {_md(a['timezone'])} is **{b['display'][-5:]}** in {_md(b['timezone'])} "
            f"({b['display'][:-7]})."
        )
    return f"It is **{out.get('display')}** ({_md(out.get('abbreviation'))}, {_md(out.get('timezone'))})."


# ---------------------------------------------------------------- params


def _devices_params(args: str) -> dict[str, Any]:
    a = args.strip().lower()
    if a in ("", "all"):
        return {}
    if a in ("online", "on"):
        return {"online_only": True}
    raise CommandError("Usage: `/devices` or `/devices online`")


def _tasks_params(args: str) -> dict[str, Any]:
    a = args.strip().lower()
    if not a:
        return {"limit": 10}
    if a.isdigit() and 0 < int(a) <= _MAX_ACTIVITY_LIMIT:
        return {"limit": int(a)}
    if re.fullmatch(r"[a-z_]{3,20}", a):
        return {"status": a, "limit": 20}
    raise CommandError("Usage: `/tasks`, `/tasks 25` or `/tasks failed`")


def _text_param(key: str, usage: str) -> Callable[[str], dict[str, Any]]:
    def build(args: str) -> dict[str, Any]:
        if not args.strip():
            raise CommandError(f"Usage: `{usage}`")
        return {key: args.strip()}

    return build


def _plugins_params(args: str) -> dict[str, Any]:
    m = re.match(r"(?i)^device\s+(.+)$", args.strip())
    if m:
        return {"device": m.group(1).strip()}
    return {"plugin": args.strip()} if args.strip() else {}


def _why_params(args: str) -> dict[str, Any]:
    a = args.strip()
    return {"trace_id": a} if a else {}


def _usage_params(args: str) -> dict[str, Any]:
    a = args.strip().lower()
    if a in ("", "me", "my"):
        return {}
    if a == "server":
        return {"scope": "server"}
    raise CommandError("Usage: `/usage` or `/usage server` (admins)")


def _activity_params(args: str) -> dict[str, Any]:
    a = args.strip()
    if not a:
        return {"limit": 10}
    if a.isdigit() and 0 < int(a) <= _MAX_ACTIVITY_LIMIT:
        return {"limit": int(a)}
    raise CommandError("Usage: `/activity` or `/activity 25`")


def _capabilities_params(args: str) -> dict[str, Any]:
    return {"query": args.strip()} if args.strip() else {}


_CONVERT_TIME = re.compile(r"^(\d{1,2}:\d{2}(?:\s*[ap]m)?)\s+(\S+)\s+(?:to|in)\s+(\S+)$", re.I)


def _time_route(args: str) -> tuple[str, dict[str, Any]]:
    a = args.strip()
    m = _CONVERT_TIME.match(a)
    if m:
        return "time.convert", {"time": m.group(1), "from_timezone": m.group(2), "to_timezone": m.group(3)}
    if not a:
        return "time.now", {}
    if " " in a:
        raise CommandError("Usage: `/time`, `/time Asia/Tokyo` or `/time 15:00 Europe/London to Asia/Tokyo`")
    return "time.now", {"timezone": a}


COMMANDS: list[SlashCommand] = [
    SlashCommand(
        "devices",
        "Devices signed in to your account",
        "/devices [online]",
        "device.list",
        _devices_params,
        format_devices,
        aliases=("device",),
    ),
    SlashCommand(
        "tasks",
        "Your recent tasks",
        "/tasks [count|status]",
        "task.list",
        _tasks_params,
        format_tasks,
        aliases=("task",),
    ),
    SlashCommand(
        "schedules",
        "Your reminders and schedules",
        "/schedules",
        "schedule.list",
        lambda a: {},
        format_schedules,
        aliases=("schedule", "reminders"),
    ),
    SlashCommand(
        "plugins",
        "Plugins and where they are installed",
        "/plugins [name | device <name>]",
        "plugin.list",
        _plugins_params,
        format_plugins,
        aliases=("plugin",),
    ),
    SlashCommand(
        "capabilities",
        "Everything PAI can do for you",
        "/capabilities [word]",
        "capability.list",
        _capabilities_params,
        format_capabilities,
        aliases=("can", "abilities"),
    ),
    SlashCommand(
        "activity",
        "Recent plugin installs and removals",
        "/activity [count]",
        "account.activity",
        _activity_params,
        format_activity,
    ),
    SlashCommand(
        "usage",
        "Your usage this month and limit (admins: /usage server)",
        "/usage [server]",
        "usage.get",
        _usage_params,
        format_usage,
    ),
    SlashCommand(
        "why",
        "Why your last request failed",
        "/why [request id]",
        "request.diagnose",
        _why_params,
        format_why,
        aliases=("whyfail",),
    ),
    SlashCommand(
        "memory",
        "Search what PAI remembers about you",
        "/memory <what>",
        "memory.search",
        _text_param("query", "/memory <what>"),
        format_memory,
        aliases=("recall",),
    ),
    SlashCommand(
        "docs",
        "Search your indexed documents",
        "/docs <what>",
        "document.search",
        _text_param("query", "/docs <what>"),
        format_docs,
        aliases=("files",),
    ),
    SlashCommand(
        "calc",
        "Calculate or convert units",
        "/calc <expression>",
        "calc.eval",
        _text_param("expression", "/calc 12*7  or  /calc 5 km to miles"),
        format_calc,
        aliases=("math",),
    ),
    SlashCommand(
        "time",
        "Current time, or convert between zones",
        "/time [zone | 15:00 A to B]",
        route=_time_route,
        format=format_time,
    ),
]
_BY_NAME: dict[str, SlashCommand] = {}
for _c in COMMANDS:
    for _n in (_c.name, *_c.aliases):
        _BY_NAME[_n] = _c


def parse(message: str) -> Parsed | None:
    """``None`` when the message is not a slash command (it goes to the normal path)."""
    m = _COMMAND_RE.match((message or "").strip())
    if not m:
        return None
    name = m.group("name").lower()
    return Parsed(command=_BY_NAME.get(name), name=name, args=(m.group("args") or "").strip())


def _unknown(name: str) -> str:
    near = [c.name for c in COMMANDS if c.name.startswith(name[:2])]
    hint = f" Did you mean {', '.join('`/' + n + '`' for n in near)}?" if near else ""
    return f"There is no `/{_md(name)}` command.{hint} Type `/help` to see the list."


# ---------------------------------------------------------------- execution

Executor = Callable[..., Awaitable[dict[str, Any]]]


def _unwrap(out: dict[str, Any]) -> dict[str, Any]:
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


def _failure(name: str, text: str) -> str:
    """The executor reports errors as 'ValueError: message'; show the message, and denials as denials."""
    m = re.match(r"^(\w+(?:Error|Exception)):\s*(.*)$", text, re.S)
    kind, msg = (m.group(1), m.group(2)) if m else ("", text)
    if kind == "PermissionError":
        return f"Not allowed: {msg}"
    return f"`/{name}` failed: {msg or text}"


async def run(
    parsed: Parsed,
    *,
    execute_action: Executor,
    user_id: str,
    session_id: str,
    source_device_id: str | None,
    request_id: str,
) -> tuple[str, str]:
    """Return ``(reply_markdown, status)`` with status ``completed`` or ``failed``. Never raises for user errors."""
    cmd = parsed.command
    if cmd is None:
        return _unknown(parsed.name), "failed"
    try:
        if cmd.route is not None:
            capability, params = cmd.route(parsed.args)
        else:
            capability, params = cmd.capability, cmd.build_params(parsed.args)
        if capability not in ALLOWED:  # a route can pick a capability at run time: re-check
            raise CommandError("That command is not available.")
        out = await execute_action(
            user_id=user_id,
            capability=capability,
            params=params,
            session_id=session_id,
            source_device_id=source_device_id,
            request_id=request_id,
        )
        return cmd.format(_unwrap(out)), "completed"
    except CommandError as exc:
        return str(exc), "failed"
    except PermissionError as exc:
        return f"Not allowed: {exc}", "failed"
    except Exception as exc:  # noqa: BLE001 - a command must answer, not 500
        return _failure(cmd.name, str(exc)), "failed"


# ---------------------------------------------------------------- registry adapter


class CapabilityCommand(ChatCommand):
    """Puts one :class:`SlashCommand` into the orchestrator's registry."""

    def __init__(self, spec: SlashCommand) -> None:
        self._spec = spec
        self.name = spec.name
        self.aliases = list(spec.aliases)
        self.description = spec.summary
        self.usage = spec.usage

    async def execute(self, args: list[str], *, context: Any, orchestrator: Any) -> CommandResult:
        parsed = parse(f"/{self.name} {' '.join(args)}")
        reply, status = await run(
            parsed,
            execute_action=orchestrator.execute_action,
            user_id=context.user_id,
            session_id=context.session_id,
            source_device_id=getattr(context, "source_device_id", None),
            request_id=context.request_id,
        )
        return CommandResult(status=status, message=reply)


def register_all(registry: CommandRegistry) -> None:
    for spec in COMMANDS:
        registry.register(CapabilityCommand(spec))

"""Reads each part of the situation from the service that owns it (PAI-MEM-013 5.2).

Every method takes the owner's id and asks the service for that user only. What leaves this file is a
``SituationLine``: a log line, a goal, a parameter, an output or an error text is never read into one.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pai.agent.models import AgentState
from pai.agent.protocol import escape_boundaries
from pai.devices.models import DeviceStatus
from pai.devices.resource_summary import ResourceState, summarize_resources
from pai.situation.models import SituationLine, SituationPart
from pai.storage.repositories.schedule import ScheduleRepository
from pai.tasks.models import TaskStatus
from pai.todo.models import DueFilter
from pai.todo.plugin import TODO_PLUGIN_ID
from pai.transfer.service import ACTIVE as TRANSFER_ACTIVE
from pai.watch.service import ACTIVE as WATCH_ACTIVE

if TYPE_CHECKING:
    from pai.agent.runtime import AgentRuntime
    from pai.devices.manager import DeviceManager
    from pai.devices.resources import DeviceResourceService
    from pai.plugins.manager import PluginManager
    from pai.storage.repositories.plan import PlanRepository
    from pai.tasks.manager import TaskManager
    from pai.todo.store import TodoStore
    from pai.transfer.service import TransferService
    from pai.watch.service import WatchService

MAX_NAME_CHARS = 60
_ROWS = 20  # the most one source reads: more than any picture shows
_DISK_FULL_PERCENT = 90
_BATTERY_LOW_PERCENT = 15
_FAILED = "failed"
_SHOWN_IN_SECONDS = 90  # a shorter duration
_SHOWN_IN_HOURS = 5400  # this long or longer
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")

Source = Callable[[str, "Asked"], Awaitable[list[SituationLine]]]


def _labels(label: str, step: str) -> bool:
    """A later stage labels its step s<stage>_<id>."""
    return label == step or (label.startswith("s") and label.endswith(f"_{step}"))


@dataclasses.dataclass(frozen=True)
class Asked:
    """What one look is about."""

    now: datetime
    recent: timedelta  # how long an ended job or a failure counts
    request_id: str | None = None  # the request that asks: its own tasks are not "other work"


def schedule_reader(sessions: Callable[[], Any]) -> Callable[[str], Awaitable[list[Any]]]:
    """A user's schedules, through a session of its own."""

    async def read(user_id: str) -> list[Any]:
        async with sessions() as session:
            return await ScheduleRepository(session).list_for_user(user_id)

    return read


def clean_name(text: object) -> str:
    """A name as one short line that cannot fake a boundary."""
    line = " ".join(_CONTROL.sub(" ", str(text or "")).split())
    return escape_boundaries(line)[:MAX_NAME_CHARS]


def _aware(when: datetime | str | None) -> datetime | None:
    if when is None:
        return None
    moment = datetime.fromisoformat(when) if isinstance(when, str) else when
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _age(now: datetime, when: datetime | str | None) -> int | None:
    moment = _aware(when)
    return max(0, int((now - moment).total_seconds())) if moment else None


def _duration(seconds: float) -> str:
    if seconds < _SHOWN_IN_SECONDS:
        return f"{int(seconds)} s"
    if seconds < _SHOWN_IN_HOURS:
        return f"{round(seconds / 60)} min"
    return f"{round(seconds / 3600)} h"


def _number(value: object) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


@dataclasses.dataclass
class SituationSources:
    """The services a look reads. One that is not there gives no lines."""

    devices: DeviceManager | None = None
    resources: DeviceResourceService | None = None
    tasks: TaskManager | None = None
    watches: WatchService | None = None
    transfers: TransferService | None = None
    agents: AgentRuntime | None = None
    schedules: Callable[[str], Awaitable[list[Any]]] | None = None  # ``ScheduleRepository.list_for_user``
    todos: TodoStore | None = None
    plugins: PluginManager | None = None
    plans: PlanRepository | None = None

    def all(self) -> dict[SituationPart, Source]:
        return {
            SituationPart.DEVICES: self.device_lines,
            SituationPart.WAITING: self.waiting_lines,
            SituationPart.WORK: self.work_lines,
            SituationPart.WATCHES: self.watch_lines,
            SituationPart.AGENTS: self.agent_lines,
            SituationPart.TRANSFERS: self.transfer_lines,
            SituationPart.SCHEDULES: self.schedule_lines,
            SituationPart.TODOS: self.todo_lines,
            SituationPart.FAILURES: self.failure_lines,
        }

    async def _device_names(self, user_id: str) -> dict[str, str]:
        if self.devices is None:
            return {}
        return {d.id: clean_name(d.name) for d in await self.devices.list_devices(user_id)}

    async def device_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.devices is None:
            return []
        lines = []
        for device in await self.devices.list_devices(user_id):
            online = device.status == DeviceStatus.ONLINE
            figures: list[str] = [str(device.device_type.value)]
            attention = False
            sharing = bool(device.allow_resource_reporting)
            latest = self.resources.latest(device.id) if self.resources is not None and sharing and online else None
            seen = summarize_resources(device.id, sharing, latest)
            if seen.state is ResourceState.LIVE:  # old or switched-off figures are not shown at all
                if (battery := seen.battery_percent) is not None:
                    figures.append(f"battery {battery:.0f}%{', charging' if seen.charging else ''}")
                    attention = battery <= _BATTERY_LOW_PERCENT and not seen.charging
                if (disk := seen.disk_used_pct) is not None and disk >= _DISK_FULL_PERCENT:
                    figures.append(f"disk {disk:.0f}% full")
                    attention = True
            lines.append(
                SituationLine(
                    part=SituationPart.DEVICES,
                    name=clean_name(device.name),
                    state=str(device.status.value),
                    detail=", ".join(figures),
                    ref=device.id,
                    age_seconds=None if online else _age(asked.now, device.last_seen),
                    needs_attention=attention,
                )
            )
        return lines

    async def waiting_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        lines: list[SituationLine] = []
        if self.tasks is not None:
            names = await self._device_names(user_id)
            for task in await self.tasks.list(user_id=user_id, status=TaskStatus.PAUSED, limit=_ROWS):
                if task.confirmation is None:  # paused by the user, not waiting for them
                    continue
                lines.append(
                    SituationLine(
                        part=SituationPart.WAITING,
                        name=clean_name(task.capability),
                        state=task.status.value,
                        detail="waits for your approval",
                        device=names.get(task.device_id or ""),
                        ref=task.id,
                        age_seconds=_age(asked.now, task.started_at or task.created_at),
                        needs_attention=True,
                    )
                )
        if self.agents is not None:
            lines += [
                SituationLine(
                    part=SituationPart.WAITING,
                    name=clean_name(agent.name),
                    state=agent.state.value,
                    detail="the agent asked you a question",  # not the question: a model wrote it
                    ref=agent.id,
                    age_seconds=_age(asked.now, agent.started_at or agent.created_at),
                    needs_attention=True,
                )
                for agent in self.agents.list(user_id, AgentState.WAITING_USER)
            ]
        return lines

    async def work_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.tasks is None:
            return []
        names = await self._device_names(user_id)
        own = f"{asked.request_id}:" if asked.request_id else None
        lines = []
        for status in (TaskStatus.RUNNING, TaskStatus.RETRYING):
            for task in await self.tasks.list(user_id=user_id, status=status, limit=_ROWS):
                if own and (task.idempotency_key or "").startswith(own):
                    continue
                running = _age(asked.now, task.started_at or task.created_at)
                lines.append(
                    SituationLine(
                        part=SituationPart.WORK,
                        name=clean_name(task.capability),
                        state=task.status.value,
                        detail=f"for {_duration(running)}" if running is not None else "",
                        device=names.get(task.device_id or ""),
                        ref=task.id,
                        age_seconds=running,
                    )
                )
        return lines

    async def watch_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.watches is None:
            return []
        names = await self._device_names(user_id)
        lines = []
        for watch in self.watches.list(user_id):
            active = watch["status"] == WATCH_ACTIVE
            ended = _age(asked.now, watch.get("finished_at"))
            if not active and (ended is None or ended > asked.recent.total_seconds()):
                continue
            # Numbers only: a watch's matched line and detail are text from a log.
            progress: Mapping[str, Any] = watch.get("progress") or {}
            figures = [
                f"{key} {value:g}"
                for key in ("percent", "step", "total")
                if (value := _number(progress.get(key))) is not None
            ]
            if active and (eta := _number(watch.get("eta_seconds"))) is not None:
                figures.append(f"about {_duration(eta)} left")
            condition = str(watch.get("condition") or "ok")
            if condition != "ok":
                figures.append(f"condition {clean_name(condition)}")
            lines.append(
                SituationLine(
                    part=SituationPart.WATCHES,
                    name=clean_name(watch["name"]),
                    state=str(watch["status"]),
                    detail=", ".join(figures),
                    device=names.get(watch["device_id"]),
                    ref=watch["id"],
                    age_seconds=ended if not active else _age(asked.now, watch.get("created_at")),
                    needs_attention=condition != "ok" or watch["status"] == "error",
                )
            )
        return lines

    async def agent_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.agents is None:
            return []
        lines = []
        for agent in self.agents.list(user_id):
            if agent.state is AgentState.WAITING_USER:  # among what waits for the user
                continue
            ended = _age(asked.now, agent.finished_at)
            if agent.state.terminal and (
                agent.state is not AgentState.FAILED or ended is None or ended > asked.recent.total_seconds()
            ):
                continue
            lines.append(
                SituationLine(
                    part=SituationPart.AGENTS,
                    name=clean_name(agent.name),
                    state=agent.state.value,
                    detail=f"{agent.steps} steps",
                    ref=agent.id,
                    age_seconds=ended
                    if agent.state.terminal
                    else _age(asked.now, agent.started_at or agent.created_at),
                    needs_attention=agent.state is AgentState.FAILED,
                )
            )
        return lines

    async def transfer_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.transfers is None:
            return []
        lines = []
        for transfer in self.transfers.list(user_id):
            status = str(transfer["status"])
            age = _age(asked.now, transfer.get("created_at"))
            failed_lately = status == _FAILED and age is not None and age <= asked.recent.total_seconds()
            if status not in TRANSFER_ACTIVE and not failed_lately:
                continue
            figures = []
            if (percent := _number(transfer.get("percent"))) is not None:
                figures.append(f"{percent:.0f}%")
            if (eta := _number(transfer.get("eta_seconds"))) is not None:
                figures.append(f"about {_duration(eta)} left")
            lines.append(
                SituationLine(
                    part=SituationPart.TRANSFERS,
                    name=clean_name(transfer.get("filename")),  # the name only, never the path
                    state=status,
                    detail=", ".join(figures),
                    device=clean_name(transfer.get("to_name")),
                    ref=transfer["id"],
                    age_seconds=age,
                    needs_attention=failed_lately,
                )
            )
        return lines

    async def schedule_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.schedules is None:
            return []
        lines = []
        for schedule in await self.schedules(user_id):
            due = _aware(schedule.next_fire_at)
            if not schedule.enabled or due is None:
                continue
            last = str(schedule.last_run_status or "")
            went_wrong = last.startswith(("fail", "skipped"))
            detail = f"next in {_duration(max(0.0, (due - asked.now).total_seconds()))}"
            lines.append(
                SituationLine(
                    part=SituationPart.SCHEDULES,
                    name=clean_name(schedule.title),
                    state="scheduled",
                    detail=f"{detail}, last run {clean_name(last)}" if went_wrong else detail,
                    ref=schedule.id,
                    needs_attention=went_wrong,
                )
            )
        return lines[:_ROWS]

    async def todo_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.todos is None or self.plugins is None:
            return []
        if not await self.plugins.is_enabled_for_user(user_id, TODO_PLUGIN_ID):
            return []
        items = {}
        for due in (DueFilter.OVERDUE, DueFilter.TODAY):
            for item in (await self.todos.page(user_id, due=due, limit=_ROWS)).items:
                items[item.id] = item
        return [
            SituationLine(
                part=SituationPart.TODOS,
                name=clean_name(item.title),
                state="overdue" if item.overdue else "due_today",
                detail=f"due {clean_name(item.due)}" if item.due else "",
                ref=item.id,
                needs_attention=item.overdue,
            )
            for item in items.values()
        ]

    async def failure_lines(self, user_id: str, asked: Asked) -> list[SituationLine]:
        if self.plans is None:
            return []
        lines = []
        for plan in await self.plans.list_recent(user_id, status=_FAILED, limit=_ROWS):
            age = _age(asked.now, plan.get("updated_at") or plan.get("created_at"))
            if age is None or age > asked.recent.total_seconds():
                continue
            classes: Mapping[str, str] = (plan.get("outcome") or {}).get("failure_classes") or {}
            steps = {str(t.get("id")): str(t.get("capability")) for t in plan.get("tasks") or []}
            failed = sorted({steps[i] for i in steps if any(_labels(label, i) for label in classes)})
            lines.append(
                SituationLine(
                    part=SituationPart.FAILURES,
                    name=clean_name(", ".join(failed) or "a request"),  # never the goal or an error text
                    state=_FAILED,
                    detail=clean_name(", ".join(sorted(set(classes.values())))),
                    age_seconds=age,
                    needs_attention=True,
                )
            )
        return lines

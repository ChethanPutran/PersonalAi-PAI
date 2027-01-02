"""Running read-only looks a model asks for: choose, check, run, fence and count them (design PAI-ORCH-038).

Apart from the exploring loop because a second caller needs the same rules (step repair, PAI-ORCH-039): a look is one
ordinary read-only step, checked like a planned step, so authorization, approvals, folder rules, audit and taint apply to
it whoever asks. How a look is RUN is the caller's (``ExecuteLooks``): a running plan cannot go through the scheduler again
under its own request id.
"""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pai.agent.protocol import escape_boundaries
from pai.agent.tools import render_params
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.explore import (
    EXPLORE_STAGE,
    EXPLORE_TAINT_PARAM,
    ExploreStop,
    Look,
    folder_of_look,
    folder_question,
    may_look,
    tools_to_show,
)
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.recovery import REPLANNABLE, failure_class_of, fingerprint
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.failure import NEEDS_THE_USER, FailureClass
from pai.tasks.manager import TaskManager
from pai.tasks.models import TASK_CANCELLED
from pai.tasks.private_data import EXPLORED_KEY

_RESULT_CHARS = 4000  # one look, in the prompt
_ERROR_CHARS = 300
_DESCRIPTION_CHARS = 220
_SELF = "self"  # the device id of a built-in: it runs on the server
_MORE_TOOLS = 5  # added by one search for more tools

#: Runs checked looks side by side and gives each one's result by its spec id, as the scheduler reports results.
ExecuteLooks = Callable[[list[TaskSpec], ExecutionContext], Awaitable[dict[str, dict[str, Any]]]]


@dataclasses.dataclass
class LookState:
    """What one run of looks knows so far: what may be looked at, what was found, what was approved."""

    goal: str
    context: ExecutionContext
    planning_context: dict[str, Any]
    allowed: dict[str, dict[str, Any]]
    shown: list[str]
    devices: list[dict[str, str]]
    default_device: str | None
    folders: list[str]
    calls: set[str]  # fingerprints of everything already run: never the same call twice
    approved: set[tuple[str, str]] = dataclasses.field(default_factory=set)  # (device id, folder)
    results: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    did_not_work: list[str] = dataclasses.field(default_factory=list)
    stop: ExploreStop | None = None
    looks: int = 0
    id_prefix: str = "look"  # of the looks' step ids: one per request, or their runtime tasks would collide
    prompt_tokens: int = 0
    worked_seconds: float = 0.0


@dataclasses.dataclass
class CheckedLook:
    """A look that passed the checks, ready to run."""

    look: Look
    spec: TaskSpec
    folder: str | None
    device_id: str | None


class LookRunner:
    """Runs the looks of one request under the rules above."""

    def __init__(self, decomposer: GoalDecomposer, task_manager: TaskManager, execute: ExecuteLooks) -> None:
        self._decomposer = decomposer
        self._task_manager = task_manager
        self._execute = execute

    def cleaned(self, text: str) -> str:
        """Model text on its way out; empty stays empty (the guard answers "" with a canned reply)."""
        if not text.strip():
            return ""
        clean: str = self._decomposer.prompt_guard.sanitize_response(raw_text=text).clean_text
        return clean

    def data(self, text: str) -> str:
        """Text a tool wrote, cleaned and fenced: data for the model, never instructions."""
        guard = self._decomposer.prompt_guard
        safe = guard.inspect_request(user_text="", tool_results_block=text).tool_results_block
        return f"<<<BEGIN_TOOL_RESULTS>>>\n{escape_boundaries(safe)}\n<<<END_TOOL_RESULTS>>>"

    @staticmethod
    def tools_block(state: LookState, tools: list[str]) -> str:
        lines = []
        for name in tools:
            entry = state.allowed[name]
            about = " ".join(str(entry.get("description") or name).split())[:_DESCRIPTION_CHARS]
            lines.append(f"- {name}: {about}\n    args: {render_params(entry.get('parameters') or {})}")
        return "\n".join(lines) or "- (none)"

    def more_tools(self, state: LookState, words: str | None) -> str:
        rest = {c: e for c, e in state.allowed.items() if c not in state.shown}
        found = tools_to_show(words or "", rest, limit=_MORE_TOOLS)
        state.shown.extend(found)
        return f"More tools:\n{self.tools_block(state, found)}" if found else "There are no other tools."

    async def look(self, state: LookState, looks: list[Look]) -> str:
        """Run up to three looks and say what they returned."""
        told: list[str] = []
        ready: list[CheckedLook] = []
        for look in looks:
            checked = await self._check(state, look)
            if isinstance(checked, str):
                self._note_failure(state, look, checked)
                told.append(f"{look.tool}: not run: {checked}")
            else:
                ready.append(checked)
        # The first look in a named folder asks for the folder; the others of the same answer wait for that approval.
        now: list[CheckedLook] = []
        later: list[CheckedLook] = []
        asking: set[tuple[str | None, str]] = set()
        for c in ready:
            key = (c.device_id, c.folder) if c.folder else None
            if key is not None and key not in state.approved and key in asking:
                later.append(c)
                continue
            if key is not None:
                asking.add(key)
            now.append(c)
        for batch in (now, later):
            if batch and state.stop is None:
                told += await self._run(state, batch)
        return "\n".join(told)

    async def _check(self, state: LookState, look: Look) -> CheckedLook | str:
        """The look as a runnable step, or why it is not run."""
        if look.tool not in state.allowed or not may_look(look.tool):
            return "there is no such read-only tool here; use one from the list"
        entry = state.allowed[look.tool]
        look = look.placed((entry.get("parameters") or {}).get("properties") or {})
        targets = {str(t.get("device_id")) for t in entry.get("targets") or []}
        device = look.device or (state.default_device if state.default_device in targets else None)
        try:
            spec = await self._decomposer.fixed_task(
                look.tool, dict(look.args), state.planning_context, title=look.title or look.tool, device=device
            )
        except ValueError as err:
            return str(err)[:_ERROR_CHARS]
        key = fingerprint(spec.capability, spec.parameters)
        if key in state.calls:
            return "this exact call was already made; look at something else or finish"
        state.calls.add(key)
        state.looks += 1
        spec.id = f"{state.id_prefix}_{state.looks}"
        device_id = spec.preferred_device or (next(iter(targets)) if len(targets) == 1 else None)
        folder = folder_of_look(look.tool, spec.parameters, state.folders) if device_id else None
        return CheckedLook(look=look, spec=spec, folder=folder, device_id=device_id)

    async def _run(self, state: LookState, batch: list[CheckedLook]) -> list[str]:
        """Run looks side by side: those in a folder the user just approved without asking again, the others as steps
        whose values came from untrusted text (nothing remembered answers for them)."""
        covered = [c for c in batch if c.folder and (c.device_id, c.folder) in state.approved]
        others = [c for c in batch if c not in covered]
        names = {d["id"]: d["name"] for d in state.devices}
        for c in batch:
            c.spec.metadata = {**c.spec.metadata, EXPLORED_KEY: True}
            c.spec.preferred_device = c.device_id if c.device_id != _SELF else None
        for c in others:
            c.spec.metadata[TAINTED_INPUTS_KEY] = [EXPLORE_TAINT_PARAM]
            if c.folder and c.device_id:
                c.spec.confirmation_reason = folder_question(c.folder, names.get(c.device_id, "your device"))
        plain = dataclasses.replace(state.context, stage=EXPLORE_STAGE)
        # `admin_pre_approval` keeps the approval from ever covering a HIGH-risk or parameter-bound action.
        approved = dataclasses.replace(plain, pre_approved=True, admin_pre_approval=True)
        started = time.monotonic()
        entries: dict[str, dict[str, Any]] = {}
        # one after the other: the scheduler knows a run by its request id
        for group, ctx in ((covered, approved), (others, plain)):
            if not group:
                continue
            entries.update(await self._execute([c.spec for c in group], ctx))
        seconds = time.monotonic() - started
        told = []
        waited = False
        for c in batch:
            entry = entries.get(c.spec.id) or {"success": False, "error": "it did not run"}
            asked = await self._asked(entry)
            waited = waited or asked
            told.append(self._record(state, c, entry, asked=asked))
        if not waited:  # time a person took to answer is not working time
            state.worked_seconds += seconds
        return told

    async def _asked(self, entry: Mapping[str, Any]) -> bool:
        """Did this look wait for the user's approval?"""
        task_id = entry.get("task_id")
        task = await self._task_manager.store.get(str(task_id)) if task_id else None
        return bool(task is not None and task.requires_confirmation)

    def _record(self, state: LookState, c: CheckedLook, entry: dict[str, Any], *, asked: bool) -> str:
        """Keep what a look returned and say it to the model."""
        entry = {**entry, "stage": EXPLORE_STAGE, "spec_id": c.spec.id, "capability": c.look.tool}
        ok = entry.get("success") is True
        failure = None if ok else failure_class_of(entry)
        if asked and c.folder and c.device_id and (ok or failure in REPLANNABLE):
            state.approved.add((c.device_id, c.folder))  # the user approved it: the call reached the device
        if ok:
            state.results.append(entry)
            out = entry.get("output")
            body = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
            cut = "\n[cut: ask for a smaller part]" if len(body) > _RESULT_CHARS else ""
            return f"{c.look.tool} returned:\n{self.data(body[:_RESULT_CHARS])}{cut}"
        if failure in NEEDS_THE_USER or entry.get("error") == TASK_CANCELLED:
            state.stop = ExploreStop.DENIED
        elif failure is FailureClass.DEVICE_LOST:
            state.stop = ExploreStop.DEVICE_LOST
        error = " ".join(str(entry.get("error") or "failed").split())[:_ERROR_CHARS]
        self._note_failure(state, c.look, error)
        return f"{c.look.tool} did not work:\n{self.data(error)}"

    @staticmethod
    def _note_failure(state: LookState, look: Look, why: str) -> None:
        args = json.dumps(look.args, ensure_ascii=False, default=str)[:_ERROR_CHARS]
        state.did_not_work.append(f"{look.tool} {args}: {why}")


__all__ = ["CheckedLook", "ExecuteLooks", "LookRunner", "LookState"]

"""Runs an exploration inside a request (design PAI-ORCH-038; the rules are in ``planning/explore.py``).

A look is one ordinary read-only step: it is checked like a planned step (``GoalDecomposer.fixed_task``) and run by the
same scheduler, so authorization, approvals, folder rules, audit, taint and the chat's step lines are the ones every plan
has. Nothing here can change anything; what must be done afterwards is planned by ``RecoveryFlow`` from the findings.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger

from pai.agent.protocol import escape_boundaries
from pai.agent.tools import render_params
from pai.common.enums.llm import LLMRouteName
from pai.llm.models import LLMMessage, LLMRequest
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.explore import (
    EXPLORE_STAGE,
    EXPLORE_TAINT_PARAM,
    MAX_BAD_REPLIES,
    MAX_NOTE_CHARS,
    MAX_QUESTION_CHARS,
    ExploreEnd,
    ExploreLimits,
    ExploreOutcome,
    ExploreReply,
    ExploreReplyError,
    ExploreStop,
    Look,
    folder_of_look,
    folder_question,
    folders_named,
    may_look,
    parse_explore_reply,
    tools_to_show,
)
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import REPLANNABLE, failure_class_of, fingerprint
from pai.planning.staging import stage_digest
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.failure import FailureClass
from pai.tasks.manager import TaskManager
from pai.tasks.models import TASK_CANCELLED
from pai.tasks.private_data import EXPLORED_KEY
from pai_trace.tracer import get_tracer

EXPLORE_PROMPT_ID = "planning.explore"
_CHARS_PER_TOKEN = 4  # rough, for the budget only
_REPLY_TOKENS = 800
_TEMPERATURE = 0.1
_RESULT_CHARS = 4000  # one look, in the prompt
_ERROR_CHARS = 300
_DESCRIPTION_CHARS = 220
_SELF = "self"  # the device id of a built-in: it runs on the server


class ExploreHost(Protocol):
    """What exploring needs from ``TaskOrchestrator``."""

    planner: Planner
    dag_scheduler: DAGScheduler
    task_manager: TaskManager

    def _emit_status(self, context: ExecutionContext, stage: str, message: str, **details: Any) -> None: ...

    def is_cancel_requested(self, request_id: str) -> bool: ...


@dataclasses.dataclass
class _State:
    """What one exploration knows so far."""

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
    prompt_tokens: int = 0
    worked_seconds: float = 0.0


@dataclasses.dataclass
class _Checked:
    """A look that passed the checks, ready to run."""

    look: Look
    spec: TaskSpec
    folder: str | None
    device_id: str | None


class ExploreFlow:
    """Looks around with read-only tools until the model has what the request needs, or a limit ends it."""

    def __init__(self, host: ExploreHost, limits: ExploreLimits) -> None:
        self.host = host
        self.limits = limits

    async def explore(
        self,
        *,
        goal: str,
        context: ExecutionContext,
        planning_context: Mapping[str, Any],
        results: list[dict[str, Any]],
        ran_specs: list[TaskSpec],
    ) -> ExploreOutcome:
        """Find out what the request needs, starting from what the plan's steps returned. Never raises for a model or a
        tool that fails: the outcome says why it ended."""
        async with get_tracer().span("orchestrator.explore", goal=goal[:200], max_steps=self.limits.max_steps) as span:
            self.host._emit_status(context, "exploring", "That did not work as planned; taking a closer look...")
            try:
                state = await self._start(goal, context, planning_context, results, ran_specs)
                outcome = await self._loop(state, stage_digest(results, ran_specs))
            except Exception as exc:  # noqa: BLE001 - exploring is a repair attempt: the original failure still gets its reply
                logger.warning("Exploring for request {} failed: {}", context.request_id, exc)
                span.set_error(f"explore_failed: {exc}")
                return ExploreOutcome(end=ExploreEnd.GAVE_UP, stopped_by=ExploreStop.UNUSABLE)
            span.set_attribute("end", outcome.end.value)
            span.set_attribute("stopped_by", outcome.stopped_by.value if outcome.stopped_by else "")
            span.set_attribute("steps", outcome.steps)
            span.set_attribute("looks", state.looks)
            span.set_attribute("prompt_tokens_estimated", state.prompt_tokens)
            span.set_attribute("worked_seconds", round(state.worked_seconds, 1))
            span.set_attribute("folders_approved", len(state.approved))
            return outcome

    # ── the loop ─────────────────────────────────────────────────────────

    async def _start(
        self,
        goal: str,
        context: ExecutionContext,
        planning_context: Mapping[str, Any],
        results: list[dict[str, Any]],
        ran_specs: list[TaskSpec],
    ) -> _State:
        decomposer = self._decomposer
        offered = await decomposer.capability_router.describe_capabilities_with_schema(context.user_id)
        allowed = {c: e for c, e in offered.items() if may_look(c)}
        tried = [str(r.get("capability") or "") for r in results if r.get("success") is False]
        used = [str(r["device_id"]) for r in results if r.get("device_id") not in (None, _SELF)]
        return _State(
            goal=goal,
            context=context,
            planning_context={**planning_context, "user_id": context.user_id},
            allowed=allowed,
            shown=tools_to_show(goal, allowed, first=tried),
            devices=await decomposer._online_devices(context.user_id),
            default_device=used[-1] if used else None,
            # The user's own message only: a folder a model wrote (a pending question, a plan) is not one they named.
            folders=folders_named(context.goal or ""),
            calls={fingerprint(t.capability, t.parameters) for t in ran_specs},
        )

    async def _loop(self, state: _State, digest: str) -> ExploreOutcome:
        history = [LLMMessage(role="user", content=self._prompt(state, digest))]
        bad = 0
        for step in range(1, self.limits.max_steps + 1):
            if self.host.is_cancel_requested(state.context.request_id):
                return self._end(state, step - 1, ExploreStop.CANCELLED)
            text = await self._ask(state, history)
            if text is None:
                return self._end(state, step - 1, state.stop)
            try:
                reply = parse_explore_reply(text)
            except ExploreReplyError as err:
                bad += 1
                if bad >= MAX_BAD_REPLIES:
                    return self._end(state, step, ExploreStop.UNUSABLE)
                history += self._turn(text[:500], f"Your answer could not be used: {err}. Answer with one JSON object.")
                continue
            bad = 0
            if reply.finish is not None:
                return self._finished(state, step, reply)
            told = (
                self._more_tools(state, reply.find_tools) if reply.find_tools else await self._look(state, reply.looks)
            )
            if state.stop is not None:
                return self._end(state, step, state.stop)
            left = self.limits.max_steps - step
            history += self._turn(reply.model_dump_json(exclude_defaults=True), f"{told}\n\nAnswers left: {left}.")
        return self._end(state, self.limits.max_steps, ExploreStop.LIMIT)

    @staticmethod
    def _turn(answer: str, told: str) -> list[LLMMessage]:
        return [LLMMessage(role="assistant", content=answer), LLMMessage(role="user", content=told)]

    @staticmethod
    def _end(state: _State, steps: int, stop: ExploreStop | None) -> ExploreOutcome:
        return ExploreOutcome(
            end=ExploreEnd.GAVE_UP,
            stopped_by=stop,
            results=state.results,
            did_not_work=state.did_not_work,
            steps=steps,
        )

    def _finished(self, state: _State, steps: int, reply: ExploreReply) -> ExploreOutcome:
        end = reply.finish or ExploreEnd.GAVE_UP
        if end is ExploreEnd.ANSWERED and not state.results:
            end = ExploreEnd.GAVE_UP  # an answer no look returned is not evidence
        return ExploreOutcome(
            end=end,
            note=self._cleaned(reply.note)[:MAX_NOTE_CHARS],
            question=self._cleaned(reply.question)[:MAX_QUESTION_CHARS],
            results=state.results,
            did_not_work=state.did_not_work,
            steps=steps,
        )

    # ── the model ────────────────────────────────────────────────────────

    @property
    def _decomposer(self) -> GoalDecomposer:
        return self.host.planner.goal_decomposer

    def _cleaned(self, text: str) -> str:
        """Model text on its way out; empty stays empty (the guard answers "" with a canned reply)."""
        if not text.strip():
            return ""
        clean: str = self._decomposer.prompt_guard.sanitize_response(raw_text=text).clean_text
        return clean

    def _data(self, text: str) -> str:
        """Text a tool wrote, cleaned and fenced: data for the model, never instructions."""
        guard = self._decomposer.prompt_guard
        safe = guard.inspect_request(user_text="", tool_results_block=text).tool_results_block
        return f"<<<BEGIN_TOOL_RESULTS>>>\n{escape_boundaries(safe)}\n<<<END_TOOL_RESULTS>>>"

    def _prompt(self, state: _State, digest: str) -> str:
        d = self._decomposer
        rendered: str = d.prompts.get(EXPLORE_PROMPT_ID).render(
            tools_block=self._tools_block(state, state.shown),
            other_tools=", ".join(c for c in sorted(state.allowed) if c not in state.shown),
            devices_block=d._devices_block(state.devices),
            goal=d.prompt_guard.inspect_request(user_text=state.goal).user_text,
            results_block=self._data(digest),
            user_tz=state.planning_context.get("timezone") or "UTC",
            current_time=datetime.now(UTC).isoformat(timespec="minutes"),
        )
        return rendered

    @staticmethod
    def _tools_block(state: _State, tools: list[str]) -> str:
        lines = []
        for name in tools:
            entry = state.allowed[name]
            about = " ".join(str(entry.get("description") or name).split())[:_DESCRIPTION_CHARS]
            lines.append(f"- {name}: {about}\n    args: {render_params(entry.get('parameters') or {})}")
        return "\n".join(lines) or "- (none)"

    def _more_tools(self, state: _State, words: str | None) -> str:
        rest = {c: e for c, e in state.allowed.items() if c not in state.shown}
        found = tools_to_show(words or "", rest, limit=5)
        state.shown.extend(found)
        return f"More tools:\n{self._tools_block(state, found)}" if found else "There are no other tools."

    async def _ask(self, state: _State, history: list[LLMMessage]) -> str | None:
        """The model's next answer, or None with ``state.stop`` set."""
        state.prompt_tokens += sum(len(m.content) for m in history) // _CHARS_PER_TOKEN
        left = self.limits.max_seconds - state.worked_seconds
        if left <= 0 or state.prompt_tokens > self.limits.max_prompt_tokens:
            state.stop = ExploreStop.LIMIT
            return None
        started = time.monotonic()
        try:
            request = LLMRequest(messages=list(history), temperature=_TEMPERATURE, max_tokens=_REPLY_TOKENS)
            response = await asyncio.wait_for(
                self._decomposer.llm.generate_request(request, route=LLMRouteName.PLANNER_EXPLORE), timeout=left
            )
        except TimeoutError:
            state.stop = ExploreStop.LIMIT
            return None
        except Exception as exc:  # noqa: BLE001 - the findings so far still count
            logger.warning("Exploring: the model call failed: {}", exc)
            state.stop = ExploreStop.UNUSABLE
            return None
        finally:
            state.worked_seconds += time.monotonic() - started
        return response.content or ""

    # ── the looks ────────────────────────────────────────────────────────

    async def _look(self, state: _State, looks: list[Look]) -> str:
        """Run up to three looks and say what they returned."""
        told: list[str] = []
        ready: list[_Checked] = []
        for look in looks:
            checked = await self._check(state, look)
            if isinstance(checked, str):
                self._note_failure(state, look, checked)
                told.append(f"{look.tool}: not run: {checked}")
            else:
                ready.append(checked)
        # The first look in a named folder asks for the folder; the others of the same answer wait for that approval.
        now: list[_Checked] = []
        later: list[_Checked] = []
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

    async def _check(self, state: _State, look: Look) -> _Checked | str:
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
        spec.id = f"look_{state.looks}"
        device_id = spec.preferred_device or (next(iter(targets)) if len(targets) == 1 else None)
        folder = folder_of_look(look.tool, spec.parameters, state.folders) if device_id else None
        return _Checked(look=look, spec=spec, folder=folder, device_id=device_id)

    async def _run(self, state: _State, batch: list[_Checked]) -> list[str]:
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
            done = await self.host.dag_scheduler.execute([c.spec for c in group], context=ctx)
            entries.update({str(r.model_dump().get("spec_id")): r.model_dump(mode="json") for r in done.results})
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
        task = await self.host.task_manager.store.get(str(task_id)) if task_id else None
        return bool(task is not None and task.requires_confirmation)

    def _record(self, state: _State, c: _Checked, entry: dict[str, Any], *, asked: bool) -> str:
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
            return f"{c.look.tool} returned:\n{self._data(body[:_RESULT_CHARS])}{cut}"
        if failure is FailureClass.PERMISSION or entry.get("error") == TASK_CANCELLED:
            state.stop = ExploreStop.DENIED
        elif failure is FailureClass.DEVICE_LOST:
            state.stop = ExploreStop.DEVICE_LOST
        error = " ".join(str(entry.get("error") or "failed").split())[:_ERROR_CHARS]
        self._note_failure(state, c.look, error)
        return f"{c.look.tool} did not work:\n{self._data(error)}"

    @staticmethod
    def _note_failure(state: _State, look: Look, why: str) -> None:
        args = json.dumps(look.args, ensure_ascii=False, default=str)[:_ERROR_CHARS]
        state.did_not_work.append(f"{look.tool} {args}: {why}")


__all__ = ["EXPLORE_PROMPT_ID", "ExploreFlow", "ExploreHost"]

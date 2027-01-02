"""The ReAct loop: think -> act -> observe, until the goal is met or a budget runs out.

One reply per step, as a JSON action. Control tools (``finish``, ``ask_user``, ``say``) are handled
here; every other tool is one of the user's capabilities, run through the orchestrator.

Safety properties kept by this loop:
  * tool output is DATA: it is sanitised, size-bounded and wrapped in a boundary; only the goal
    and live user messages are instructions;
  * every tool call gets a unique call id (so a repeated action really runs again);
  * a denied or failed action comes back as an observation the model must react to;
  * hard budgets: steps, wall-clock time, per-tool timeout, wait-for-user timeout.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from loguru import logger

from pai.agent.models import AgentEventKind, AgentState
from pai.agent.protocol import (
    ProtocolError,
    ToolCall,
    canonical_reply,
    escape_boundaries,
    parse_reply,
    wrap_observation,
)
from pai.agent.run import AgentRun
from pai.agent.tools import CONTROL_TOOLS, ToolContext, control_schema, validate_args
from pai.llm.context_window import ContextFull, PromptTooLarge
from pai.llm.limits import UsageLimitExceeded
from pai.llm.models import LLMMessage
from pai_trace.tracer import get_tracer

OBSERVATION_PREVIEW = (
    4000  # a full screen listing (default observation_max_chars); 500 cut it off around the 11th element
)
HISTORY_CHAR_BUDGET = 150_000


class LLMClient(Protocol):
    async def complete(self, messages: list[LLMMessage], *, temperature: float, max_tokens: int) -> str: ...


class PromptTemplate(Protocol):
    def render(self, **variables: Any) -> str: ...


Filter = Callable[[str], str]
Guides = Callable[[str, str], Awaitable[str]]  # (user id, goal) -> the guides that fit, as text
#: (user id, goal, tool names, the run's id) -> what is running or waiting, as text (PAI-MEM-013)
RunningNow = Callable[[str, str, list[str], str], Awaitable[str]]


@dataclass
class _Turn:
    assistant: str  # the model's (normalised) reply; "" for a user-message turn
    feedback: str  # what the model is told next (observation / error / user message)
    collapsed: str  # stand-in once this turn is old
    keep: bool = False  # never collapse (user messages)


_CHARS_PER_TOKEN = 4  # rough estimate for the run budget; exact counts are not available from the client


def _identity(text: str) -> str:
    return text


async def _no_guides(user_id: str, goal: str) -> str:
    return ""


async def _nothing_running(user_id: str, goal: str, tools: list[str], agent_id: str) -> str:
    return ""


class ReactLoop:
    def __init__(
        self,
        *,
        llm: LLMClient,
        prompt: Callable[[], PromptTemplate],
        observation_filter: Filter = _identity,
        response_filter: Filter = _identity,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._llm = llm
        self._prompt = prompt
        self._obs_filter = observation_filter
        self._resp_filter = response_filter
        self.guides: Guides = _no_guides  # set once the skills exist (AgentRuntime.use_guides)
        self.running_now: RunningNow = _nothing_running  # AgentRuntime.use_situation
        self._sleep = sleep

    # ── public ───────────────────────────────────────────────────────────
    async def run(self, run: AgentRun, *, resume: bool = False) -> None:
        lim = run.spec.limits
        deadline = time.monotonic() + lim.max_runtime_seconds
        system = self._prompt().render(
            # The default name is cut from the goal, so it gets the same treatment as the goal itself.
            agent_name=escape_boundaries(" ".join(run.name.split()))[:80],
            goal=escape_boundaries(run.spec.goal),
            tools_block=run.tools.render_catalog(),
            max_steps=lim.max_steps,
            guides_block=await self.guides(run.user_id, run.spec.goal),
            # once, at the start: a run asks its status tools for anything newer
            situation_block=await self.running_now(run.user_id, run.spec.goal, run.tools.names(), run.id),
        )
        history: list[_Turn] = self._history_from_events(run) if resume else []
        format_errors = 0
        await run.set_state(AgentState.RUNNING)
        first_step = run.steps + 1 if resume else 1  # a resumed run keeps counting against its budget

        for step in range(first_step, lim.max_steps + 1):
            run.steps = step
            await run.wait_if_paused()
            if time.monotonic() >= deadline:
                return await run.fail("max_runtime: the time budget ran out")

            for text in run.drain_inbox():
                history.append(
                    _Turn(
                        "", f"USER MESSAGE (live, from the user — follow it): {escape_boundaries(text)}", "", keep=True
                    )
                )

            reply = await self._ask_model(run, system, history, deadline)
            if reply is None:
                return  # run already failed
            try:
                call = parse_reply(reply)
            except ProtocolError as exc:
                format_errors += 1
                await run.emit(AgentEventKind.ERROR, category="format", error=str(exc))
                if format_errors >= lim.max_format_errors:
                    return await run.fail(f"format: {format_errors} unusable replies in a row ({exc})")
                history.append(
                    _Turn(
                        reply[:500],
                        f"FORMAT ERROR: {exc}. Reply with exactly ONE JSON object: "
                        '{"thought": "...", "action": {"tool": "<name>", "args": {...}}}',
                        "[an earlier reply was not valid JSON]",
                    )
                )
                continue
            format_errors = 0

            # Empty text is skipped, not filtered: PromptGuard answers "" with a canned
            # "Okay — I've handled that" reply, which would show up as a made-up thought.
            thought = self._resp_filter(call.thought) if call.thought.strip() else ""
            if thought:
                await run.emit(AgentEventKind.THOUGHT, step=step, text=thought)
            await run.emit(AgentEventKind.ACTION, step=step, tool=call.tool, args=call.args)

            if call.tool in CONTROL_TOOLS:
                done = await self._control(run, call, history, step)
                if done:
                    return
                continue

            feedback, collapsed = await self._call_tool(run, call, step)
            history.append(_Turn(canonical_reply(call), feedback, collapsed))
            if run.denials >= lim.max_denials:
                return await run.fail(f"permission_denied: {run.denials} actions were refused; stopping")

        await run.fail(f"max_steps: used all {lim.max_steps} steps without finishing")

    @staticmethod
    def _history_from_events(run: AgentRun) -> list[_Turn]:
        """Rebuild what the model had seen from the saved events (action + observation pairs and the user's
        messages), so a resumed run carries on instead of starting over. Ends with a note that the world may
        have moved on while it was stopped."""
        history: list[_Turn] = []
        pending: ToolCall | None = None
        thought = ""
        for e in run.log.snapshot():
            d = e.data
            if e.kind is AgentEventKind.THOUGHT:
                thought = str(d.get("text") or "")
            elif e.kind is AgentEventKind.ACTION:
                tool = str(d.get("tool") or "")
                pending = None if tool in CONTROL_TOOLS else ToolCall(tool, dict(d.get("args") or {}), thought)
                thought = ""
            elif e.kind is AgentEventKind.OBSERVATION and pending is not None:
                preview = str(d.get("preview") or "")
                if d.get("ok", True):
                    history.append(
                        _Turn(
                            canonical_reply(pending),
                            wrap_observation(pending.tool, preview),
                            f"[earlier result of {pending.tool}: ok]",
                        )
                    )
                else:
                    history.append(
                        _Turn(
                            canonical_reply(pending),
                            f"ERROR from {pending.tool}: {escape_boundaries(preview)}",
                            f"[earlier {pending.tool} call failed]",
                        )
                    )
                pending = None
            elif e.kind is AgentEventKind.USER:
                history.append(
                    _Turn(
                        "",
                        f"USER MESSAGE (live, from the user — follow it): "
                        f"{escape_boundaries(str(d.get('text') or ''))}",
                        "",
                        keep=True,
                    )
                )
        if pending is not None:
            # The last action was started but its result was never saved (the server stopped mid-call). It may or may
            # not have happened, so it is NOT run again by us: the model is told, and decides after checking.
            history.append(
                _Turn(
                    canonical_reply(pending),
                    f"SYSTEM NOTE: your last call to {pending.tool} was interrupted before its result was "
                    "recorded. It may or may not have taken effect. Check the current state first; repeat "
                    "it only if it clearly did not happen and it is still needed.",
                    f"[earlier {pending.tool} call: interrupted, outcome unknown]",
                    keep=True,
                )
            )
        history.append(
            _Turn(
                "",
                "SYSTEM NOTE: you were stopped (the server restarted or you were paused) and "
                "have now been resumed. The device or screen may have changed meanwhile: observe "
                "again before acting on anything you saw earlier.",
                "",
                keep=True,
            )
        )
        return history

    # ── model I/O ────────────────────────────────────────────────────────
    async def _ask_model(self, run: AgentRun, system: str, history: list[_Turn], deadline: float) -> str | None:
        lim = run.spec.limits
        full_window = lim.history_full_observations
        messages = self._messages(system, history, full_window)
        run.prompt_tokens_estimated += sum(len(m.content) for m in messages) // _CHARS_PER_TOKEN
        if run.prompt_tokens_estimated > lim.max_prompt_tokens:
            await run.fail(f"token_budget: the run used about {run.prompt_tokens_estimated} prompt tokens")
            return None
        last: Exception | None = None
        attempt = -1
        while attempt < lim.llm_retries:
            attempt += 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await run.fail("max_runtime: the time budget ran out")
                return None
            try:
                async with get_tracer().span(
                    "agent.model_call",
                    agent_id=run.id,
                    step=run.steps,
                    attempt=attempt + 1,
                    message_count=len(messages),
                ):
                    return await asyncio.wait_for(
                        self._llm.complete(messages, temperature=lim.temperature, max_tokens=lim.max_tokens),
                        timeout=remaining,
                    )
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                await run.fail("max_runtime: the time budget ran out")
                return None
            except UsageLimitExceeded:
                raise  # not retryable: the runtime turns it into the "usage limit" end state
            except Exception as exc:  # noqa: BLE001 - retried and reported on the run
                last = exc
                logger.warning("agent {} LLM call failed (attempt {}): {}", run.id, attempt + 1, exc)
                await run.emit(AgentEventKind.ERROR, category="llm", error=f"{type(exc).__name__}: {exc}"[:300])
                if isinstance(exc, PromptTooLarge) and full_window > 0:
                    # The history does not fit the model's window (ISS-0212): collapse older observations further
                    # (down to none) and ask again; this does not use up a retry.
                    full_window //= 2
                    messages = self._messages(system, history, full_window)
                    attempt -= 1
                    continue
                if isinstance(exc, (PromptTooLarge, ContextFull)):
                    break  # the same prompt will not fit on the next try
                if attempt < lim.llm_retries:
                    await self._sleep(min(2**attempt, 5))
        await run.fail(f"llm_error: {type(last).__name__}: {last}"[:300])
        return None

    @staticmethod
    def _messages(system: str, history: list[_Turn], full_window: int) -> list[LLMMessage]:
        raw: list[LLMMessage] = [
            LLMMessage("system", system),
            LLMMessage("user", "Begin. Reply with your first JSON action."),
        ]
        n = len(history)
        budget = HISTORY_CHAR_BUDGET
        for i in range(n - 1, -1, -1):  # newest first, so the budget keeps the recent ones
            t = history[i]
            recent = i >= n - full_window
            fb = t.feedback if (recent or t.keep) and budget > 0 else (t.collapsed or "[earlier step omitted]")
            budget -= len(fb) + len(t.assistant)
            raw.insert(2, LLMMessage("user", fb))
            if t.assistant:
                raw.insert(2, LLMMessage("assistant", t.assistant))
        merged: list[LLMMessage] = []  # providers differ on consecutive same-role turns
        for m in raw:
            if merged and merged[-1].role == m.role == "user":
                merged[-1] = LLMMessage("user", merged[-1].content + "\n\n" + m.content)
            else:
                merged.append(m)
        return merged

    # ── control tools ────────────────────────────────────────────────────
    async def _control(self, run: AgentRun, call: ToolCall, history: list[_Turn], step: int) -> bool:
        """Returns True when the run is over."""
        err = validate_args(control_schema(call.tool), call.args)
        if err:
            history.append(
                _Turn(
                    canonical_reply(call),
                    f"ERROR: invalid arguments for {call.tool}: {err}",
                    f"[{call.tool}: invalid arguments]",
                )
            )
            await run.emit(AgentEventKind.ERROR, category="args", tool=call.tool, error=err)
            return False

        if call.tool == "finish":
            await run.complete(self._resp_filter(str(call.args["result"])))
            return True

        if call.tool == "say":
            text = self._resp_filter(str(call.args["text"]))
            await run.emit(AgentEventKind.MESSAGE, text=text)
            history.append(_Turn(canonical_reply(call), "OK: the user was told.", "[told the user]"))
            return False

        # ask_user
        question = self._resp_filter(str(call.args["question"]))
        options = [self._resp_filter(str(o)) for o in call.args.get("options") or []][:10]
        async with get_tracer().span("agent.ask_user", agent_id=run.id, step=step, option_count=len(options)) as span:
            asked_at = time.monotonic()
            answer = await run.ask(question, options, run.spec.limits.ask_timeout_seconds)
            span.set_attribute("wait_ms", round((time.monotonic() - asked_at) * 1000, 1))
            span.set_attribute("outcome", "answered" if answer is not None else "timeout")
        if answer is None:
            await run.fail("user_timeout: no answer to the agent's question in time")
            return True
        history.append(
            _Turn(
                canonical_reply(call),
                f"USER MESSAGE (answer to your question — follow it): {escape_boundaries(answer)}",
                "",
                keep=True,
            )
        )
        return False

    # ── capability tools ─────────────────────────────────────────────────
    async def _call_tool(self, run: AgentRun, call: ToolCall, step: int) -> tuple[str, str]:
        """Run one tool; returns (what the model is told, short stand-in for later)."""
        lim = run.spec.limits
        tool = run.tools.get(call.tool)
        if tool is None:
            names = ", ".join(run.tools.names() + list(CONTROL_TOOLS))
            return await self._failed(run, call, f"unknown tool {call.tool!r}. Use one of: {names}")

        denied_key = f"{call.tool}:{json.dumps(call.args, sort_keys=True, default=str)}"
        if denied_key in run.denied_calls:
            run.denials += 1
            return await self._failed(
                run, call, "DENIED earlier: this exact action was refused and is not run again. Choose another way or finish."
            )

        err = validate_args(tool.spec.parameters, call.args)
        if err:
            return await self._failed(run, call, f"invalid arguments: {err}")

        ctx = ToolContext(
            user_id=run.user_id,
            agent_id=run.id,
            session_id=run.session_id,
            step=step,
            call_id=f"{run.id}:{step}:{uuid.uuid4().hex[:8]}",
            device_id=run.spec.device_id,
            source_device_id=run.spec.origin_device_id,
        )
        try:
            # call_id is the request id the orchestrator traces the action under (its own trace).
            async with get_tracer().span(
                "agent.tool_call", agent_id=run.id, step=step, tool=call.tool, call_id=ctx.call_id
            ):
                result = await asyncio.wait_for(tool.run(call.args, ctx), timeout=lim.tool_timeout_seconds)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            return await self._failed(
                run,
                call,
                f"the tool did not finish within {lim.tool_timeout_seconds:.0f}s "
                "(it may still be running); do not assume it succeeded",
            )
        except PermissionError as exc:
            run.denied_calls.add(denied_key)
            run.denials += 1
            return await self._failed(
                run,
                call,
                "DENIED. Do not retry this action or look for a way around it; ask the user or finish and explain.",
                detail=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - a tool failure is reported to the model as the observation
            return await self._failed(run, call, type(exc).__name__, detail=str(exc))

        body = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
        truncated = len(body) > lim.observation_max_chars
        body = self._obs_filter(body[: lim.observation_max_chars]) + ("\n[output truncated]" if truncated else "")
        await run.emit(
            AgentEventKind.OBSERVATION,
            step=step,
            tool=call.tool,
            ok=True,
            preview=body[:OBSERVATION_PREVIEW],
            truncated=truncated,
        )
        return wrap_observation(call.tool, body), f"[earlier result of {call.tool}: ok]"

    async def _failed(self, run: AgentRun, call: ToolCall, reason: str, *, detail: str = "") -> tuple[str, str]:
        """``reason`` is the agent's own wording; ``detail`` is error text a tool or service wrote (untrusted).

        The detail goes through the observation filter and the tool-result boundary like any tool output, on one
        line, so it cannot imitate a ``USER MESSAGE`` line or an instruction (ISS-0085).
        """
        reason = reason[:1000]
        safe_detail = ""
        if detail:
            one_line = " ".join(detail.split())[:1000]
            safe_detail = self._obs_filter(one_line)
        preview = f"{reason}: {safe_detail}" if safe_detail else reason
        await run.emit(AgentEventKind.OBSERVATION, step=run.steps, tool=call.tool, ok=False, preview=preview)
        told = f"ERROR from {call.tool}: {escape_boundaries(reason)}"
        if safe_detail:
            told += "\n" + wrap_observation(call.tool, safe_detail)
        return told, f"[earlier {call.tool} call failed]"

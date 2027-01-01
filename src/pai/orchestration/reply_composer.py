"""How a request answers the user (PAI-ORCH-037 step 3): the reply a model writes from the results, the planner's own
answer said as it is, or one question back.

Everything a model or a tool wrote passes the prompt guard on the way in and the streaming sanitizer on the way out.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger

from pai.common.enums.llm import LLMRouteName
from pai.documents.attachments import MAX_ATTACHMENTS, Attachment, render_block
from pai.event_bus.events import EventType
from pai.llm.breakdown import CAPABILITIES, HISTORY, MEMORY, TOOL_DATA, USER_PROMPT, estimate_tokens, prompt_breakdown
from pai.llm.context_window import PromptTooLarge
from pai.llm.models import LLMMessage, LLMRequest
from pai.memory.manager import MemoryManager
from pai.memory.summary import HISTORY_WINDOW, compose_history
from pai.orchestration.abilities import abilities_block, ability_detail
from pai.orchestration.capability_router import CapabilityRouter
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.result_block import fit_json
from pai.orchestration.streaming import ChatDeltaEvent, ChatReplyDoneEvent, ReplySink
from pai.planning.planner import Planner
from pai.prompts.shrink import reply_steps, shrink
from pai.prompts.tracker import PromptVersionTracker
from pai.security.guards.llm_guard import PromptGuard
from pai.security.guards.stream_guard import StreamingSanitizer
from pai.storage.repositories.chat import ChatRepository
from pai_prompts.registry import PromptRegistry
from pai_prompts.shrink import cuts_summary
from pai_trace.tracer import get_tracer, set_attribute_once

_RETRY_PATTERNS = [
    re.compile(r"\bretry\b", re.I),
    re.compile(r"\btry\s+again\b", re.I),
    re.compile(r"\bagain\b", re.I),
    re.compile(r"\bredo\b", re.I),
    re.compile(r"\brepeat\b", re.I),
    re.compile(r"\bdo\s+(?:it|that)\s+again\b", re.I),
    re.compile(r"\bcontinue\b", re.I),
    re.compile(r"\bsame\b", re.I),
    re.compile(r"\bwhy\s+did\s+(?:it|that|the\s+last\s+\w+)\s+fail\b", re.I),
    re.compile(r"\bwhat\s+happened\b", re.I),
    re.compile(r"\b(?:didn'?t|did\s+not)\s+work\b", re.I),
]


#: Parameter of ``chat.ask`` with the text a script printed before its question (never offered to a model).
BEFORE_KEY = "before"


def _raw_answer_block(raw: str) -> str:
    """The planner's draft / raw material for the reply, as DATA: clipped, boundary tokens escaped."""
    from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, (raw or "").strip()[:4000])


def _escape_block(text: str) -> str:
    """Boundary tokens escaped (the outcome lines are built by code from ids and codes; this is defence in depth)."""
    from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, text or "")


def _steps_block(prior_results: list[Any]) -> str:
    """One line per step the system really ran: ``capability: status``. The reply may only claim these."""
    lines = []
    for r in prior_results or []:
        if not isinstance(r, dict):
            continue
        cap = " ".join(str(r.get("capability") or "unknown").split())[:80]
        status = " ".join(str(r.get("status") or ("completed" if r.get("success") else "failed")).split())[:20]
        lines.append(f"- {cap}: {status}")
    return "\n".join(lines) or "(none)"


def _looks_like_retry(text: str) -> bool:
    return any(p.search(text) for p in _RETRY_PATTERNS)


class ReplyHost(Protocol):
    """What writing a reply needs from ``TaskOrchestrator``."""

    planner: Planner
    prompts: PromptRegistry
    prompt_guard: PromptGuard
    prompt_tracker: PromptVersionTracker
    capability_router: CapabilityRouter
    memory_manager: MemoryManager
    chat_repo: ChatRepository
    chat_reply_temperature: float
    chat_reply_max_tokens: int
    goal_tokens_trace_size: int
    prompt_trace_max_size: int
    memory_block_max_size: int
    memory_recall_limit: int
    tool_summary_block_max_size: int

    async def _publish(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        distributed: bool = False,
    ) -> None: ...

    def _to_dict(self, value: Any) -> dict[str, Any]: ...


class ReplyComposer:
    """Writes the reply and sends it to the reply sink and the event bus."""

    def __init__(self, host: ReplyHost) -> None:
        self.host = host

    async def _deliver(self, text: str, *, context: ExecutionContext, reply_sink: ReplySink | None = None) -> str:
        """Show text the planner wrote, as it is, with no model call: cleaned like any model text on its way out
        (secrets, tool-call syntax), then pushed to the reply sink and the event bus like a streamed reply."""
        sanitizer = StreamingSanitizer(self.host.prompt_guard)
        sanitizer.feed(text)
        sanitizer.flush()
        reply = sanitizer.fallback_reply if sanitizer.needs_fallback() else sanitizer.text.strip()
        if reply_sink is not None:
            try:
                await reply_sink.on_delta(reply)
                await reply_sink.on_done(reply)
            except Exception as exc:  # noqa: BLE001 - a slow/broken consumer must not lose the text
                logger.warning("reply_sink failed for a direct reply: {}", exc)
        await self.host._publish(
            EventType.CHAT_DELTA,
            ChatDeltaEvent(session_id=context.session_id, request_id=context.request_id, seq=1, delta=reply).model_dump(
                mode="json"
            ),
        )
        await self.host._publish(
            EventType.CHAT_REPLY_DONE,
            ChatReplyDoneEvent(session_id=context.session_id, request_id=context.request_id, text=reply).model_dump(
                mode="json"
            ),
        )
        return reply

    async def say(self, *, answer: str, context: ExecutionContext, reply_sink: ReplySink | None = None) -> str:
        """``chat.reply`` with raw=false: the planner's own answer goes to the user. No model call."""
        tracer = get_tracer()
        async with tracer.span("orchestrator.chat_direct", request_id=context.request_id) as span:
            reply = await self._deliver(answer.strip(), context=context, reply_sink=reply_sink)
            span.set_attribute("llm_calls", 0)
            span.set_attribute("reply", reply)
            return reply

    async def ask(
        self,
        *,
        task: Any,
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
    ) -> str:
        """``chat.ask``: put the planner's ONE question to the user, with its options. Calls no model.

        The text is plan output (a model wrote it), so it is cleaned like any model text on its way out (secrets,
        tool-call syntax) and clipped; options are listed after it so the user can answer in a word. The request is
        then waiting for the user: their next message answers it and the request is planned again with that answer.
        """
        tracer = get_tracer()
        async with tracer.span("orchestrator.chat_ask", request_id=context.request_id) as span:
            params = self.host._to_dict(task).get("parameters") or {}
            question = " ".join(str(params.get("question") or "").split())[:300]
            if not question:
                question = "Could you tell me a bit more about what you would like me to do?"
            options = params.get("options")
            if isinstance(options, (list, tuple)):
                shown = [" ".join(str(o).split())[:60] for o in list(options)[:10] if o is not None and str(o).strip()]
                if shown:
                    question = f"{question} Options: {', '.join(shown)}."
            before = str(params.get(BEFORE_KEY) or "").strip()  # what a script printed before it asked
            if before:
                question = f"{before}\n\n{question}"
            reply = await self._deliver(question, context=context, reply_sink=reply_sink)
            span.set_attribute("llm_calls", 0)
            span.set_attribute("reply", reply)
            span.set_attribute("awaiting_user", True)
            return reply

    async def compose(
        self,
        *,
        goal: str,
        task: Any,
        context: ExecutionContext,
        prior_results: list[dict[str, Any]],
        reply_sink: ReplySink | None = None,
        raw_answer: str = "",
        outcome_block: str = "",
    ) -> str:
        """Generate a natural-language reply via the LLM (streamed).

        Injects:
        • Live capabilities   — one line per family; all of them only when
                                the user asks what PAI can do (`abilities`)
        • Chat history        — recent turns in this session
        • Memory              — past sessions; on retry, this session's
                                failed turn is included too (with its error)

        The three sources are complementary, not redundant: history gives
        conversational continuity (even on success), memory gives long-term
        recall, and the retry path threads the needle by surfacing the
        detailed failure reason that only memory has (``raw_result``).
        """
        tracer = get_tracer()

        async with tracer.span(
            "orchestrator.chat_reply",
            goal=goal[: self.host.goal_tokens_trace_size],
            prior_result_count=len(prior_results),
        ) as span:
            task_dict = self.host._to_dict(task)
            params = task_dict.get("parameters") or {}
            tone = params.get("tone", "friendly")
            # Retry intent: when the user says "try again" / "what happened"
            # / "why did it fail", we surface the previous attempt from
            # *this* session in the memory block. Otherwise it stays excluded.
            is_retry = _looks_like_retry(goal or "")
            modality = "voice" if (context.metadata or {}).get("mode") == "voice" else "text"
            span.set_attribute("modality", modality)
            span.set_attribute("tone", tone)
            span.set_attribute("is_retry", is_retry)

            # ── 1. Live capabilities ──
            capability_block = ""
            current_capabilities: set[str] = set()
            if self.host.capability_router is not None:
                try:
                    caps_by_id = await self.host.capability_router.describe_capabilities_with_schema(context.user_id)
                    current_capabilities = set(caps_by_id.keys())
                    if caps_by_id:
                        detail = ability_detail(goal)
                        capability_block = abilities_block(caps_by_id, detail)
                        span.set_attribute("capability_detail", detail.value)
                        span.set_attribute("capability_count", len(caps_by_id))
                        set_attribute_once(
                            span,
                            "capabilities",
                            sorted(caps_by_id.keys()),
                        )
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.warning(
                        "Failed to fetch capabilities for chat prompt: {}",
                        exc,
                    )

            # ── 2. Chat history (recent turns in this session) ──
            history_block = ""
            if self.host.chat_repo is not None and context.session_id:
                try:
                    msgs = await self.host.chat_repo.recent_messages(
                        context.session_id,
                        user_id=context.user_id,
                        limit=HISTORY_WINDOW,
                    )
                    if msgs:
                        history_block = "\n".join(
                            f"{getattr(m, 'role', 'unknown')}: {str(getattr(m, 'content', '') or '')[:300]}"
                            for m in msgs
                        )
                        span.set_attribute("history_message_count", len(msgs))
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.warning("Failed to fetch chat history: {}", exc)
                    span.set_error(f"history_fetch_failed: {exc}")

            # The running summary of the turns older than those (PAI-MEM-008; "" while off): data, guarded with the history.
            summary_text = ""
            summarizer = getattr(self.host, "session_summarizer", None)
            if summarizer is not None:
                summary_text = await summarizer.summary_for(context.user_id, context.session_id)
                if summary_text:
                    span.set_attribute("history_summary_tokens", estimate_tokens(summary_text))

            # ── 3. Memories ──
            #
            # exclude_session=False on retry: the *current* session's failed
            # turn lives in memory with `raw_result` metadata that carries the
            # actual error (e.g. "camera device busy"). Excluding the session
            # would drop that, leaving the LLM with only the sanitized chat
            # text ("I'm sorry, I couldn't take the photo") and no reason.
            #
            # include_failed follows the same switch — auto-derived inside
            # recall_for_prompt, passed explicitly here for clarity.
            memory_block = ""
            if self.host.memory_manager is not None:
                memory_block = await self.host.memory_manager.recall_for_prompt(
                    goal,
                    user_id=context.user_id,
                    limit=self.host.memory_recall_limit,
                    session_id=context.session_id,
                    exclude_session=not is_retry,
                    current_capabilities=current_capabilities,
                    include_failed=is_retry,
                )
                memory_block = memory_block[: self.host.memory_block_max_size]
                span.set_attribute("memory_injected", bool(memory_block))

            # ── 4. Tool results ──
            prior_results_block = ""
            if prior_results:
                prior_results_block = fit_json(prior_results, self.host.tool_summary_block_max_size)

            # ── 4a. Attached files (untrusted data, text only; chat route resolved + clipped them) ──
            attachment_items = [
                Attachment(
                    id="",
                    name=str(a.get("name") or "file"),
                    text=str(a.get("text") or ""),
                    truncated=bool(a.get("truncated")),
                )
                for a in ((context.metadata or {}).get("attachments") or [])[:MAX_ATTACHMENTS]
                if isinstance(a, dict)
            ]
            attachments_block = render_block(attachment_items)
            span.set_attribute("attachments", bool(attachments_block))

            # ── 4b. INSPECT + SANITIZE INPUTS (pre-LLM) ──
            inspection = self.host.prompt_guard.inspect_request(
                user_text=goal,
                memory_block=memory_block,
                history_block=compose_history(summary_text, history_block),
                tool_results_block=prior_results_block,
                attachments_block=attachments_block,
                span=span,
            )

            # ── 5. Render via registry (was: inline system_prompt + user_msg) ──
            template = self.host.prompts.get("chat.reply")

            # The guard's output, not the originals: boundary tokens in any of them are already escaped, so none of
            # them can close its own envelope and start writing instructions.
            def _render_reply(insp: Any) -> str:
                return template.render(
                    goal=insp.user_text,
                    capability_block=capability_block,
                    memory_block=insp.memory_block,
                    history_block=insp.history_block,
                    prior_results_block=insp.tool_results_block,
                    steps_block=_steps_block(prior_results),
                    raw_answer_block=_raw_answer_block(raw_answer),
                    tone=tone,
                    is_retry=is_retry,
                    modality=modality,
                    intent="reply",
                    clarify_question="",
                    clarify_options="",
                    user_profile_block=str((context.user_preferences or {}).get("profile_block") or ""),
                    attachments_block=insp.attachments_block,  # boundary tokens escaped by the guard
                    outcome_block=_escape_block(outcome_block),  # code-built verdict lines (outcome_check)
                )

            prompt = _render_reply(inspection)
            span.set_attribute("prompt", prompt[: self.host.prompt_trace_max_size])
            span.set_attribute("prompt_length", len(prompt))
            prompt_tokens_by_part = prompt_breakdown(
                prompt,
                {
                    CAPABILITIES: capability_block,
                    HISTORY: history_block,
                    MEMORY: memory_block,
                    TOOL_DATA: prior_results_block,
                    USER_PROMPT: goal,
                },
            )
            span.set_attribute("prompt_tokens_estimate", prompt_tokens_by_part)

            # ── 5b. Track version (non-fatal) ──
            await self.host.prompt_tracker.record(
                template=template,
                rendered_text=prompt,
                user_id=context.user_id,
                session_id=context.session_id,
                span=span,
                extra={
                    "is_retry": is_retry,
                    "tone": tone,
                    "prior_result_count": len(prior_results),
                    "injection_tags": [t for t, _ in inspection.injection_tags],
                },
            )

            # ── 6. Stream the reply; sanitize incrementally (post-LLM guard) ──
            sanitizer = StreamingSanitizer(self.host.prompt_guard)
            finish_reason: str | None = None
            usage = None
            seq = 0

            async def _out(piece: str) -> None:
                nonlocal seq
                if not piece:
                    return
                seq += 1
                if seq == 1:
                    # What the user feels: request start -> first streamed token (route, planning, recall, LLM).
                    span.set_attribute(
                        "first_token_ms_since_request",
                        round((datetime.now(UTC) - context.created_at).total_seconds() * 1000),
                    )
                if reply_sink is not None:
                    try:
                        await reply_sink.on_delta(piece)
                    except Exception as exc:  # noqa: BLE001 - a slow/broken consumer must not kill the reply
                        logger.warning("reply_sink.on_delta failed: {}", exc)
                await self.host._publish(
                    EventType.CHAT_DELTA,
                    ChatDeltaEvent(
                        session_id=context.session_id, request_id=context.request_id, seq=seq, delta=piece
                    ).model_dump(mode="json"),
                )

            shrunk_once = False
            while True:
                try:
                    async for chunk in self.host.planner.llm.stream_request(
                        LLMRequest(
                            messages=[LLMMessage(role="user", content=prompt)],
                            temperature=self.host.chat_reply_temperature,
                            max_tokens=self.host.chat_reply_max_tokens,
                            breakdown=prompt_tokens_by_part,
                        ),
                        route=LLMRouteName.CHAT,
                    ):
                        if chunk.delta:
                            await _out(sanitizer.feed(chunk.delta))
                        if chunk.finish_reason:
                            finish_reason = chunk.finish_reason
                        if chunk.usage is not None:
                            usage = chunk.usage
                    await _out(sanitizer.flush())
                    break
                except PromptTooLarge as too_big:
                    # Refused before anything was streamed (PAI-LLM-009): give up the least valuable text in a fixed order
                    # (PAI-MEM-007) and ask once more. The guard runs again on what is kept.
                    if shrunk_once or seq:
                        span.set_error(f"llm_failed: {too_big}")
                        raise
                    shrunk_once = True

                    def _reply_inputs(st: dict[str, Any]) -> Any:
                        return self.host.prompt_guard.inspect_request(
                            user_text=goal,
                            memory_block=st["memory"],
                            history_block=compose_history(st["summary"], st["history"]),
                            tool_results_block=(fit_json(st["results"], st["results_max"]) if st["results"] else ""),
                            attachments_block=render_block(st["attachments"]),
                            span=span,
                        )

                    scale = min(1.6, max(0.8, too_big.prompt_tokens / max(1, estimate_tokens(prompt))))
                    shrunk = shrink(
                        {
                            "history": history_block,
                            "summary": summary_text,
                            "memory": memory_block,
                            "attachments": attachment_items,
                            "results": prior_results,
                            "results_max": self.host.tool_summary_block_max_size,
                        },
                        reply_steps(),
                        lambda st: _render_reply(_reply_inputs(st)),
                        need_tokens=too_big.over_by + max(0, self.host.chat_reply_max_tokens - 256),
                        scale=scale,
                    )
                    for k, v in cuts_summary(shrunk).items():
                        span.set_attribute(f"shrink_{k}", v)
                    logger.warning(
                        "Reply prompt too large for the model window; shrank {} -> {} est. tokens ({})",
                        shrunk.tokens_before,
                        shrunk.tokens_after,
                        [c.step for c in shrunk.cuts],
                    )
                    if not shrunk.cuts:
                        span.set_error(f"llm_failed: {too_big}")
                        raise
                    prompt = _render_reply(_reply_inputs(shrunk.state))
                    prompt_tokens_by_part = prompt_breakdown(
                        prompt,
                        {
                            CAPABILITIES: capability_block,
                            HISTORY: compose_history(shrunk.state["summary"], shrunk.state["history"]),
                            MEMORY: shrunk.state["memory"],
                            TOOL_DATA: "",
                            USER_PROMPT: goal,
                        },
                    )
                except Exception as exc:
                    span.set_error(f"llm_failed: {exc}")
                    raise

            if sanitizer.needs_fallback():
                await _out(sanitizer.fallback_reply)
                reply = sanitizer.fallback_reply
            else:
                reply = sanitizer.text.strip()
            span.set_attribute("guard.response.tool_calls_stripped", sanitizer.stats.tool_calls_stripped)
            span.set_attribute("guard.response.secrets_redacted", sanitizer.stats.secrets_redacted)
            span.set_attribute("guard.response.jailbreak_success", sanitizer.stats.jailbreak_markers > 0)

            if reply_sink is not None:
                try:
                    await reply_sink.on_done(reply)
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.warning("reply_sink.on_done failed: {}", exc)
            await self.host._publish(
                EventType.CHAT_REPLY_DONE,
                ChatReplyDoneEvent(session_id=context.session_id, request_id=context.request_id, text=reply).model_dump(
                    mode="json"
                ),
            )

            span.set_attribute("reply", reply)
            span.set_attribute("reply_length", len(reply))
            span.set_attribute("finish_reason", finish_reason)
            if usage is not None:
                span.set_attribute("prompt_tokens", usage.prompt_tokens)
                span.set_attribute("completion_tokens", usage.completion_tokens)
                span.set_attribute("total_tokens", usage.total_tokens)

            if finish_reason == "length":
                logger.warning(
                    "chat reply truncated at max_tokens={} (request={})",
                    self.host.chat_reply_max_tokens,
                    context.request_id,
                )

            logger.info(
                "Chat reply generated: request={} length={} finish_reason={} sanitized=%s",
                context.request_id,
                len(reply),
                finish_reason,
                sanitizer.stats.tool_calls_stripped or sanitizer.stats.secrets_redacted,
            )
            return reply

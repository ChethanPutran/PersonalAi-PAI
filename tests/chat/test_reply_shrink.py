"""PAI-MEM-007 on the reply path: a PromptTooLarge before anything streams is answered by shrinking once and asking again."""
import pytest
from types import SimpleNamespace

from pai.config.models.prompts import PromptRegistryConfig, PromptsGuardConfig
from pai.llm.context_window import PromptTooLarge
from pai.llm.models import LLMStreamChunk
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.models import TaskSpec
from pai.prompts.registry import PromptRegistry
from pai.security.guards.llm_guard import PromptGuard


class _LLM:
    def __init__(self, refuse_times):
        self.refuse_times, self.prompts = refuse_times, []

    async def stream_request(self, request, route=None):
        self.prompts.append(request.messages[0].content)
        if len(self.prompts) <= self.refuse_times:
            raise PromptTooLarge("chat", "m", 4096, 4000, 900)
        yield LLMStreamChunk(delta="Here you go. ")
        yield LLMStreamChunk(finish_reason="stop")


class _Tracker:
    async def record(self, **kw): ...


def _orchestrator(llm):
    o = object.__new__(TaskOrchestrator)
    o.capability_router = None
    o.chat_repo = None
    o.memory_manager = None
    o.prompt_guard = PromptGuard(PromptsGuardConfig())
    o.prompts = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))
    o.prompt_tracker = _Tracker()
    o.planner = SimpleNamespace(llm=llm)
    o.goal_tokens_trace_size, o.memory_recall_limit, o.memory_block_max_size = 300, 5, 4000
    o.tool_summary_block_max_size, o.prompt_trace_max_size = 4000, 4000
    o.chat_reply_max_tokens, o.chat_reply_temperature = 500, 0.7

    async def _publish(*a, **k): ...
    o._publish = _publish
    return o


def _ctx(text):
    return ExecutionContext(user_id="u", session_id="s",
                            metadata={"attachments": [{"name": "big.txt", "text": text, "truncated": False}]})


_TASK = TaskSpec(id="t", name="chat", input="hi", type="one_shot", capability="chat.reply")


async def test_the_reply_shrinks_the_attachment_once_and_succeeds():
    llm = _LLM(refuse_times=1)
    o = _orchestrator(llm)
    reply = await o._chat_reply(goal="summarize it", task=_TASK, context=_ctx("zz " * 12_000), prior_results=[])
    assert reply.startswith("Here you go")
    assert len(llm.prompts) == 2 and len(llm.prompts[1]) < len(llm.prompts[0])
    assert "shortened" in llm.prompts[1].lower()                      # the model is told the file was cut


async def test_still_too_large_after_the_shrink_raises_the_clear_error():
    llm = _LLM(refuse_times=5)
    o = _orchestrator(llm)
    with pytest.raises(PromptTooLarge):
        await o._chat_reply(goal="summarize it", task=_TASK, context=_ctx("zz " * 12_000), prior_results=[])
    assert len(llm.prompts) == 2                                      # one shrink, one retry

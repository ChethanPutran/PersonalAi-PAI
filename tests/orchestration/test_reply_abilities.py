"""What the reply prompt says PAI can do: a line per family, the whole list only for a question about it (ISS-0454)."""

from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401  (registers the family summaries)
from pai.config.models.prompts import PromptRegistryConfig, PromptsGuardConfig
from pai.llm.models import LLMStreamChunk
from pai.orchestration.abilities import AbilityDetail, abilities_block, ability_detail
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.models import TaskSpec
from pai.prompts.registry import PromptRegistry
from pai.security.guards.llm_guard import PromptGuard

CAPS = {
    "transfer.cancel": {"description": "Cancel one of the user's file transfers"},
    "transfer.send": {"description": "Send a file from one device to another"},
    "camera.capture": {"description": "Take one still photo with the webcam"},
    "camera.record": None,
}


@pytest.mark.parametrize(
    "goal",
    [
        "What can you do?",
        "what all can you do",
        "What else can you do with my files?",
        "what are you capable of",
        "How can you help me?",
        "list your capabilities",
        "Show me all the capabilities you have",
        "tell me about your features",
    ],
)
def test_a_question_about_abilities_gets_the_whole_list(goal):
    assert ability_detail(goal) is AbilityDetail.FULL


@pytest.mark.parametrize(
    "goal",
    [
        "Take a photo",
        "What is my location?",
        "what do you think about lenses",
        "summarize the features of this phone",
        "what can I do in Goa",
        "",
    ],
)
def test_any_other_request_gets_a_line_per_family(goal):
    assert ability_detail(goal) is AbilityDetail.FAMILIES


def test_the_family_list_names_every_family_and_no_single_capability():
    block = abilities_block(CAPS, AbilityDetail.FAMILIES)
    assert "- camera: tools: capture, record" in block
    assert "- transfer: Send files between the user's devices" in block
    assert "transfer.cancel" not in block and "still photo" not in block


def test_the_full_list_has_every_capability_with_its_description():
    block = abilities_block(CAPS, AbilityDetail.FULL)
    assert "- transfer.send: Send a file from one device to another" in block
    assert block.splitlines()[2] == "- camera.record"  # no description: the id alone


def test_nothing_to_offer_leaves_the_block_out():
    assert abilities_block({}, AbilityDetail.FAMILIES) == "" == abilities_block({}, AbilityDetail.FULL)


async def _reply_prompt(goal):
    """The prompt the real reply step sends for ``goal``."""
    seen = []

    class LLM:
        async def stream_request(self, request, route=None):
            seen.append(request.messages[0].content)
            yield LLMStreamChunk(delta="ok ")
            yield LLMStreamChunk(finish_reason="stop")

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return CAPS

    class Tracker:
        async def record(self, **kw): ...

    async def _publish(*a, **k): ...

    o = object.__new__(TaskOrchestrator)
    o.capability_router, o.memory_manager, o.chat_repo = Router(), None, None
    o.prompt_guard = PromptGuard(PromptsGuardConfig())
    o.prompts = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))
    o.prompt_tracker, o.planner, o._publish = Tracker(), SimpleNamespace(llm=LLM()), _publish
    o.goal_tokens_trace_size, o.memory_recall_limit, o.memory_block_max_size = 300, 5, 4000
    o.tool_summary_block_max_size, o.prompt_trace_max_size = 4000, 4000
    o.chat_reply_max_tokens, o.chat_reply_temperature = 500, 0.7
    task = TaskSpec(id="t", name="chat", input="hi", type="one_shot", capability="chat.reply")
    await o._chat_reply(goal=goal, task=task, context=ExecutionContext(user_id="u", session_id="s"), prior_results=[])
    return seen[0]


async def test_the_real_reply_prompt_is_short_unless_the_user_asks_what_pai_can_do():
    short, full = await _reply_prompt("Take a photo"), await _reply_prompt("What can you do?")
    assert "- camera: tools: capture, record" in short and "still photo" not in short
    assert "- camera.capture: Take one still photo" in full

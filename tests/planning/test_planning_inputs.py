"""What is collected for a planning call, apart from how the plan is then written (PAI-ORCH-044, 4.1)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pai.config.models.prompts import PromptRegistryConfig, PromptsGuardConfig
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, CHAT_CAPABILITY_ID, GoalDecomposer
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.staging import CONTINUE_CAPABILITY_ID
from pai.prompts.registry import PromptRegistry
from pai.security.guards.llm_guard import PromptGuard

GOAL = "please take my photo with the camera"
TOOLS = {
    **{f"files.{name}": f"{name} a file" for name in ("list", "read", "copy", "write", "delete")},
    "camera.capture": "Take a photo with the camera",
    "flashlight.set": "Turn the flashlight on",
    "browser.navigate": "Open a web page",
    "location.get": "Where the device is",
    "contacts.search": "Find a contact",
    "clipboard.read": "Read the clipboard",
    "audio.volume": "Set the volume",
    "notes.create": "Write a note",
    CONTINUE_CAPABILITY_ID: "Plan the rest later",
}


class _Span:
    def set_attribute(self, name: str, value: object) -> None: ...


class _Router:
    async def describe_capabilities_with_schema(self, user_id: str) -> dict[str, dict[str, Any]]:
        return {name: {"description": text, "parameters": {"type": "object"}} for name, text in TOOLS.items()}


class _Chat:
    async def recent_messages(self, session_id: str, *, user_id: str, limit: int) -> list[SimpleNamespace]:
        return [SimpleNamespace(role="user", content="hello"), SimpleNamespace(role="assistant", content="hi")]


class _Guides:
    async def block_for(self, user_id: str, goal: str) -> str:
        return "### Tone"


@pytest.fixture
def decomposer() -> GoalDecomposer:
    """A decomposer without a model: collecting must not need one."""
    parts: dict[str, Any] = {  # Any: simple stand-ins
        "llm": None,
        "memory_manager": None,
        "prompt_tracker": None,
        "capability_router": _Router(),
        "chat_repo": _Chat(),
    }
    made = GoalDecomposer(
        **parts,
        prompt_registry=PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        prompt_guard=PromptGuard(PromptsGuardConfig()),
    )
    made.capability_retrieval = True
    return made


async def _collect(decomposer: GoalDecomposer, goal: str = GOAL, **options: Any) -> PlanningInputs:
    context = {"user_id": "u", "session_id": "s", **options.pop("context", {})}
    return await decomposer.collect_inputs(goal, context, _Span(), **options)


async def test_the_prompt_gets_what_fits_and_the_check_gets_everything(decomposer: GoalDecomposer) -> None:
    decomposer.guides = _Guides()
    inputs = await _collect(decomposer, context={"timezone": "Asia/Kolkata"})
    assert "camera.capture" in inputs.shown and "clipboard.read" not in inputs.shown
    assert inputs.shown.keys() < inputs.capabilities.keys()
    assert {CHAT_CAPABILITY_ID, CHAT_ASK_CAPABILITY_ID} <= inputs.capabilities.keys()
    assert "camera.capture" in inputs.chosen_tools
    assert inputs.history == "user: hello\nassistant: hi"
    assert (inputs.guides, inputs.timezone, inputs.is_retry) == ("### Tone", "Asia/Kolkata", False)


async def test_a_missed_tool_is_added_to_what_was_shown(decomposer: GoalDecomposer) -> None:
    first = await _collect(decomposer)
    second = await _collect(decomposer, missed=["clipboard.read"])
    assert second.missed == ["clipboard.read"]
    assert first.shown.keys() | {"clipboard.read"} <= second.shown.keys() < second.capabilities.keys()
    assert second.minimal_shown is not None and "clipboard.read" in second.minimal_shown


async def test_everything_can_be_shown(decomposer: GoalDecomposer) -> None:
    inputs = await _collect(decomposer, show_all=True)
    assert inputs.shown == inputs.capabilities


async def test_only_the_allowed_tools_are_collected(decomposer: GoalDecomposer) -> None:
    inputs = await _collect(decomposer, context={"only_capabilities": ["notes.create"]})
    assert inputs.capabilities.keys() == {"notes.create", CHAT_CAPABILITY_ID, CHAT_ASK_CAPABILITY_ID}


@pytest.mark.parametrize("staged", [True, False])
async def test_a_later_stage_is_offered_only_with_staged_planning(decomposer: GoalDecomposer, staged: bool) -> None:
    decomposer.staged_planning = staged
    inputs = await _collect(decomposer)
    assert inputs.offer_continue is staged
    assert (CONTINUE_CAPABILITY_ID in inputs.capabilities, CONTINUE_CAPABILITY_ID in inputs.shown) == (staged, staged)

"""What a planning model may know for one goal, collected once and the same for every way a plan is written.

``GoalDecomposer.collect_inputs`` fills it: the tools that fit the goal, the devices, their folders, the conversation and
the memory. Nothing in it is guarded yet: whoever writes a prompt from it passes the texts through ``PromptGuard``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.files import DeviceFolders
from pai.memory.known_names import KnownName
from pai.memory.repair_lessons import RepairLesson


class PlanningInputs(BaseModel):
    """Everything collected for one planning call. What changes per request and is not collected (feedback on the last
    plan, results of a stage, attachments) stays in the request's context."""

    model_config = ConfigDict(frozen=True)

    # Any: a tool's entry as the capability router describes it (texts, JSON schemas, targets)
    capabilities: dict[str, dict[str, Any]] = Field(
        description="Everything the user may use now; a plan is checked against it"
    )
    shown: dict[str, dict[str, Any]] = Field(description="The part of it that fits the goal, for the prompt")
    minimal_shown: dict[str, dict[str, Any]] | None = Field(
        default=None, description="After a miss: what is enough when the prompt has to get smaller"
    )
    chosen_tools: list[str] = Field(
        default_factory=list, description="Tools picked for this goal, not merely always offered"
    )
    missed: list[str] = Field(
        default_factory=list, description="Tools the last plan used without having been shown them"
    )

    devices: list[dict[str, str]] = Field(default_factory=list, description="Online devices: id, name, type, offers")
    offline_devices: list[dict[str, str]] = Field(default_factory=list)
    folders: dict[str, DeviceFolders] = Field(default_factory=dict, description="Device id to its folders")

    history: str = Field(default="", description="The last messages of the chat")
    summary: str = Field(default="", description="A summary of the messages before those")
    memory: str = ""
    guides: str = Field(default="", description="The user's guides that fit the goal")
    situation: str = Field(default="", description="What is running or waiting now, the parts this request needs")
    known_names: list[KnownName] = Field(default_factory=list, description="Confirmed names the goal uses")
    repair_hints: list[RepairLesson] = Field(default_factory=list, description="What repaired a shown tool before")

    timezone: str = "UTC"
    is_retry: bool = Field(default=False, description='The message only says "try again"')
    offer_continue: bool = Field(default=False, description="The plan may end with `plan.continue`")

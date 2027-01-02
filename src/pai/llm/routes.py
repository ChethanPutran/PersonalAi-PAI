"""The route catalogue (design PAI-LLM-011): what each ``LLMRouteName`` is for, shown in admin Settings and used by the
startup model check. The provider and model of every route are CONFIG (``llm_routes`` in config/config.yaml), never code.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from pai.common.enums.llm import LLMRouteName


class RouteGroup(StrEnum):
    """Where a route is listed in Settings."""

    GENERAL = "general"
    PLANNING = "planning"
    CHAT = "chat"
    AGENTS = "agents"
    TOOLS = "tools"
    ADMIN = "admin"


class RouteSpec(BaseModel):
    """One catalogue entry. ``needs_tools``: the model must support tool use (models.yaml), checked at startup."""

    model_config = ConfigDict(frozen=True)

    name: LLMRouteName
    group: RouteGroup
    label: str
    description: str
    needs_tools: bool = False


def _spec(name: LLMRouteName, group: RouteGroup, label: str, description: str, *, tools: bool = False) -> RouteSpec:
    return RouteSpec(name=name, group=group, label=label, description=description, needs_tools=tools)


R, G = LLMRouteName, RouteGroup
ROUTE_SPECS: dict[LLMRouteName, RouteSpec] = {
    s.name: s
    for s in (
        _spec(
            R.DEFAULT, G.GENERAL, "Default", "A call that names no route (tests and tooling; nothing in the server)."
        ),
        _spec(R.PLANNER, G.PLANNING, "Plan", "Goal to task plan (strict JSON), first attempt.", tools=True),
        _spec(
            R.PLANNER_CORRECTION,
            G.PLANNING,
            "Plan correction",
            "Planning again after the checker refused a plan (plan_feedback).",
            tools=True,
        ),
        _spec(
            R.PLANNER_NEXT_STAGE,
            G.PLANNING,
            "Next stage",
            "Staged planning: the next stage, planned from the earlier stage's results.",
            tools=True,
        ),
        _spec(
            R.PLANNER_RECOVERY,
            G.PLANNING,
            "Recovery replan",
            "Replacing the steps that failed (orchestrator.replan_on_failure).",
            tools=True,
        ),
        _spec(
            R.PLANNER_EXPLORE,
            G.PLANNING,
            "Look around",
            "After a reading step failed: choosing what to look at next (orchestration.explore_on_failure).",
            tools=True,
        ),
        _spec(
            R.PLANNER_STEP_REPAIR,
            G.PLANNING,
            "Step repair",
            "A step failed on a wrong value: looking it up and correcting it (orchestration.step_repair).",
            tools=True,
        ),
        _spec(
            R.PLANNER_OUTLINE,
            G.PLANNING,
            "Outline",
            "Hierarchical planning: the outline of milestones before the detailed plan.",
            tools=True,
        ),
        _spec(
            R.PLANNER_EXPAND,
            G.PLANNING,
            "Outline step",
            "Hierarchical planning: the detailed steps of one outline milestone.",
            tools=True,
        ),
        _spec(
            R.PLANNER_SCRIPT,
            G.PLANNING,
            "Plan as a script",
            "Goal to a short Python script that PAI checks and turns into steps, corrections included.",
        ),
        _spec(
            R.PLANNER_CAPABILITY_SELECT,
            G.PLANNING,
            "Capability selection",
            "Picks which capability families the planner is shown (capability_retrieval llm / hybrid).",
        ),
        _spec(
            R.SKILL_DRAFT,
            G.PLANNING,
            "Skill draft",
            "Writing a skill the user asked for (the user reviews and saves it).",
            tools=True,
        ),
        _spec(R.CHAT, G.CHAT, "Reply", "Chat replies and voice replies (latency matters most)."),
        _spec(R.CHAT_ROUTER, G.CHAT, "Chat or act", "The fast router's one small call: chat only, or plan an action."),
        _spec(R.CHAT_SUMMARY, G.CHAT, "Conversation summary", "Folds older chat turns into a running summary."),
        _spec(
            R.MEMORY_EXTRACT, G.CHAT, "Memory curation", "After each turn: facts, people/places and a gist to remember."
        ),
        _spec(R.AGENT, G.AGENTS, "Agents", "Long-running ReAct agents (JSON actions).", tools=True),
        _spec(R.VISION, G.TOOLS, "Vision", "image.describe and OCR with the vision engine (needs a vision model)."),
        _spec(R.TOOL_TEXT, G.TOOLS, "Text tools", "text.summarize, document.summarize and document.ask."),
        _spec(R.TOOL_REASON, G.TOOLS, "Server reasoning", "The server executor's llm_reason step."),
        _spec(R.ADMIN_AI, G.ADMIN, "Admin Ask AI", "The admin panel's troubleshooting assistant.", tools=True),
        _spec(R.ADMIN_CODE_REVIEW, G.ADMIN, "Code review", "The dev-tools code review (reviews chunks of code)."),
    )
}
del R, G

ROUTES_NEEDING_TOOLS: frozenset[str] = frozenset(str(s.name) for s in ROUTE_SPECS.values() if s.needs_tools)

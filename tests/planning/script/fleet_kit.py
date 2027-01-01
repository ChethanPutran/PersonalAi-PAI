"""The catalogue of the simulated fleet (a server, a laptop, a phone) with the newest plugin manifests."""

from __future__ import annotations

from typing import Any

from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.models import ScriptIssue, ScriptLimits
from pai.planning.script.tool_checks import GoalWords, check_tools
from tests.planning.live import fleet, harness

GOAL = "how far is the airport from here"


class NoSpan:
    """A trace span that keeps nothing."""

    def set_attribute(self, *_: Any) -> None:
        """Ignore the attribute."""


async def fleet_inputs(tmp_path: Any, goal: str = GOAL, retrieval: str = "off") -> PlanningInputs:
    """What the planner may know in the simulated fleet."""
    planner = await fleet.build_fleet_planner(tmp_path, retrieval)
    context = {"user_id": harness.USER_ID, "session_id": "script"}
    return await planner.goal_decomposer.collect_inputs(goal, context, NoSpan())


def check(script: str, inputs: PlanningInputs, goal: str = "", requester: str = fleet.LAPTOP) -> list[ScriptIssue]:
    """The language check and, when it passes, the tool checks."""
    catalogue = ScriptCatalogue(inputs, requester)
    program = parse_script(script, catalogue, ScriptLimits())
    if isinstance(program, list):
        return program
    return check_tools(program, catalogue, GoalWords(goal=goal, folders=inputs.folders))


def texts(issues: list[ScriptIssue]) -> str:
    """Every finding as the model reads it."""
    return "\n".join(f"{issue.text} ({issue.hint})" for issue in issues)

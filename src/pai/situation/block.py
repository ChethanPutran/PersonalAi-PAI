"""The RUNNING NOW block of the planner prompts (PAI-MEM-013 5.5): the parts this request needs, as short lines."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from zoneinfo import ZoneInfo

from pai.situation.models import Situation, SituationLine, SituationPart
from pai.situation.select import POINTED_PARTS, points_at_something, wanted_parts
from pai.situation.service import SituationService

NOTHING = "Nothing of that kind is running, waiting or due."
#: The tool that ends one line of a part. Without it "cancel that one" goes to whichever tool is called cancel.
STOPS = {
    SituationPart.WATCHES: "watch.stop",
    SituationPart.AGENTS: "agent.cancel",
    SituationPart.TRANSFERS: "transfer.cancel",
}
_ENDED = frozenset({"finished", "error", "stopped", "expired", "completed", "failed", "cancelled", "done"})


def _can_be_meant(line: SituationLine) -> bool:
    """Whether "stop it" could mean this line: still running or waiting. A finished job or a failed request cannot."""
    return line.part in POINTED_PARTS and line.part is not SituationPart.FAILURES and line.state not in _ENDED


def _line(line: SituationLine, stops: Mapping[SituationPart, str]) -> str:
    facts = [line.state.replace("_", " ")]
    if line.detail:
        facts.append(line.detail)
    if line.device:
        facts.append(f"on {line.device}")
    if line.ref:
        facts.append(f"id {line.ref}")
        if line.part in stops and line.state not in _ENDED:
            facts.append(f"stopped with {stops[line.part]}")
    return f'- {line.part.value}: "{line.name}": {", ".join(facts)}'


def render(
    picture: Situation,
    max_chars: int,
    timezone: str = "UTC",
    *,
    pointed: bool = False,
    stops: Mapping[SituationPart, str] = STOPS,
) -> str:
    """The picture as text, cut at whole lines. It says what it could not read or had to leave out."""
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError):
        zone = ZoneInfo("UTC")
    text = [f"as of {picture.taken_at.astimezone(zone):%H:%M}"]
    left_out = picture.dropped
    used = len(text[0])
    # For "stop it" what can be meant comes first: a job that just ended is newer, and a model takes the first line.
    lines = sorted(picture.lines, key=lambda s: not _can_be_meant(s)) if pointed else picture.lines
    for position, line in enumerate(lines):
        row = _line(line, stops)
        if used + len(row) + 1 > max_chars:
            left_out += len(lines) - position
            break
        text.append(row)
        used += len(row) + 1
    if not picture.lines and not picture.missing:
        text.append(NOTHING)
    if pointed and not picture.missing:  # counted in code: a model counts badly, and acts on all of them
        text.append(f'Lines the words "it" or "that one" could mean: {sum(_can_be_meant(s) for s in picture.lines)}')
    if left_out:
        text.append(f"{left_out} more not shown.")
    if picture.missing:
        text.append(f"Could not read: {', '.join(p.value for p in picture.missing)}.")
    return "\n".join(text)


class SituationBlock:
    """What the planner is shown of the situation, for one request."""

    def __init__(self, service: SituationService) -> None:
        self.service = service

    async def block_for(
        self, user_id: str, goal: str, tools: Iterable[str], *, timezone: str, request_id: str | None = None
    ) -> str:
        """The block, or "" when it is switched off or the request needs none of it.

        ``tools``: those picked for this goal (not every tool shown: that would put the block on every request).
        """
        if not (self.service.enabled and self.service.in_planner):
            return ""
        parts = wanted_parts(goal, {tool.split(".")[0] for tool in tools})
        if not parts:
            return ""
        picture = await self.service.snapshot(user_id, parts, request_id=request_id)
        return render(picture, self.service.max_chars, timezone, pointed=points_at_something(goal))

    async def for_agent(self, user_id: str, goal: str, tools: Iterable[str], agent_id: str, *, timezone: str) -> str:
        """The block an agent run starts with: like the planner's, but never the run itself, and "" when there is
        nothing to show. A line only names a stop tool the agent was given."""
        if not (self.service.enabled and self.service.in_planner):
            return ""
        given = set(tools)
        parts = wanted_parts(goal, {tool.split(".")[0] for tool in given})
        if not parts:
            return ""
        picture = await self.service.snapshot(user_id, parts)
        others = [line for line in picture.lines if line.ref != agent_id]
        if not others:
            return ""
        return render(
            picture.model_copy(update={"lines": others}),
            self.service.max_chars,
            timezone,
            stops={part: tool for part, tool in STOPS.items() if tool in given},
        )

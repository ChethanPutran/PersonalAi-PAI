"""The RUNNING NOW block of the planner prompts (PAI-MEM-013 5.5): the parts this request needs, as short lines."""

from __future__ import annotations

from collections.abc import Iterable
from zoneinfo import ZoneInfo

from pai.situation.models import Situation, SituationLine
from pai.situation.select import wanted_parts
from pai.situation.service import SituationService

NOTHING = "Nothing of that kind is running, waiting or due."


def _line(line: SituationLine) -> str:
    facts = [line.state.replace("_", " ")]
    if line.detail:
        facts.append(line.detail)
    if line.device:
        facts.append(f"on {line.device}")
    if line.ref:
        facts.append(f"id {line.ref}")
    return f'- {line.part.value}: "{line.name}": {", ".join(facts)}'


def render(picture: Situation, max_chars: int, timezone: str = "UTC") -> str:
    """The picture as text, cut at whole lines. It says what it could not read or had to leave out."""
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError):
        zone = ZoneInfo("UTC")
    text = [f"as of {picture.taken_at.astimezone(zone):%H:%M}"]
    left_out = picture.dropped
    used = len(text[0])
    for position, line in enumerate(picture.lines):
        row = _line(line)
        if used + len(row) + 1 > max_chars:
            left_out += len(picture.lines) - position
            break
        text.append(row)
        used += len(row) + 1
    if not picture.lines and not picture.missing:
        text.append(NOTHING)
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
        return render(picture, self.service.max_chars, timezone)

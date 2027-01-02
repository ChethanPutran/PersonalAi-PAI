"""Answers that need no model: "stop it", "how is it going?", "is anything wrong?" (PAI-MEM-013 7.3).

On a real server the model stopped the wrong job, printed raw lines and took 73 seconds for these. Only a message that
is nothing but such a phrase is answered here; anything longer is planned as before.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from pai.agent.models import AgentState
from pai.planning.models import Plan, TaskSpec
from pai.situation.block import STOPS
from pai.situation.models import Situation, SituationLine, SituationPart
from pai.situation.select import POINTED_PARTS
from pai.transfer.service import ACTIVE as TRANSFER_ACTIVE
from pai.watch.service import ACTIVE as WATCH_ACTIVE

if TYPE_CHECKING:
    from pai.situation.service import SituationService

_LEAD = r"^\W*(?:(?:and|ok|okay|now|please|can you|could you|hey)\W+)*"
_TAIL = r"(?:[\s,]+(?:now|please|for now|so far|right now))?[\s?.!]*$"
_IT = r"(?:it|that|this|that one|that job|the job)"
_STOP = re.compile(rf"{_LEAD}(?:stop|cancel|kill|abort) {_IT}{_TAIL}", re.IGNORECASE)
_HOW = re.compile(
    rf"{_LEAD}(?:how(?:'s| is| are| far is| far along is) {_IT}(?: (?:going|doing|coming(?: along)?|getting on|along))?"
    rf"|is {_IT} (?:done|finished|ready|stuck|(?:still )?(?:running|going))(?: yet)?){_TAIL}",
    re.IGNORECASE,
)
_WHOLE = re.compile(
    rf"{_LEAD}(?:is (?:there )?anything (?:wrong|broken|failing|waiting(?: for me)?|stuck)|what did i miss"
    r"|what needs my attention|is everything (?:ok|okay|fine|all right|alright|working)"
    rf"|what(?:'s| is) (?:going on|happening|running)){_TAIL}",
    re.IGNORECASE,
)
#: The parameter that names the one thing a stop tool ends.
_STOP_PARAMETER = {
    SituationPart.WATCHES: "watch_id",
    SituationPart.AGENTS: "agent_id",
    SituationPart.TRANSFERS: "transfer_id",
}
_RUNNING_STATES = {
    SituationPart.WATCHES: frozenset({WATCH_ACTIVE}),
    SituationPart.AGENTS: frozenset(s.value for s in AgentState if not s.terminal),
    SituationPart.TRANSFERS: frozenset(TRANSFER_ACTIVE),
}
#: "it" may also be one of these, which only the planner can act on.
_PLANNER_PARTS = frozenset({SituationPart.WAITING, SituationPart.WORK, SituationPart.SCHEDULES})


class DirectAnswer(BaseModel):
    """What to do without a model: say ``reply``, or call ``capability`` (the reply then reports what happened)."""

    reply: str = ""
    capability: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)  # Any: JSON values of the capability


def _what(line: SituationLine) -> str:
    """One line as a sentence part."""
    if line.part is SituationPart.FAILURES:
        return f"a request that failed ({line.name})"
    if line.part is SituationPart.DEVICES:
        return f"{line.name}: {line.state}, {line.detail}"
    kind = {
        SituationPart.WATCHES: "watch",
        SituationPart.AGENTS: "agent",
        SituationPart.TRANSFERS: "transfer",
        SituationPart.SCHEDULES: "schedule",
        SituationPart.TODOS: "to-do",
        SituationPart.WAITING: "approval or question",
        SituationPart.WORK: "task",
    }[line.part]
    state = line.state.replace("_", " ")
    facts = [fact for fact in (state, line.detail) if fact]
    if line.device:
        facts.append(f"on {line.device}")
    return f'{kind} "{line.name}": {", ".join(facts)}'


def _listed(title: str, lines: list[SituationLine]) -> str:
    return "\n".join([title, *(f"- {_what(line)}" for line in lines)])


def _unread(picture: Situation) -> str:
    return f"I could not check: {', '.join(p.value for p in picture.missing)}." if picture.missing else ""


def _overview(picture: Situation) -> str:
    wrong = [s for s in picture.lines if s.needs_attention]
    devices = [s for s in picture.lines if s.part is SituationPart.DEVICES and not s.needs_attention]
    other = [s for s in picture.lines if not s.needs_attention and s.part is not SituationPart.DEVICES]
    text = [_listed("These need your attention:", wrong) if wrong else "Nothing needs your attention."]
    if other:
        text.append(_listed("Running or coming up:", other))
    if online := [s.name for s in devices if s.state == "online"]:
        text.append(f"Online: {', '.join(online)}.")
    if offline := [s.name for s in devices if s.state != "online"]:
        text.append(f"Offline: {', '.join(offline)}.")
    if picture.dropped:
        text.append(f"{picture.dropped} more not shown.")
    if picture.missing:
        text.append(_unread(picture))
    return "\n\n".join(text)


def _stop(picture: Situation) -> DirectAnswer | None:
    running = [s for s in picture.lines if s.part in STOPS and s.state in _RUNNING_STATES[s.part]]
    if picture.missing or any(s.part in _PLANNER_PARTS for s in picture.lines):
        return None
    if not running:
        return DirectAnswer(reply="Nothing is running that I could stop.")
    if len(running) > 1:
        return DirectAnswer(reply=_listed("Which one should I stop?", running))
    line = running[0]
    # A watch is found by its name too, which the user can check in the approval; an id cannot be.
    value = line.name if line.part is SituationPart.WATCHES else line.ref
    return DirectAnswer(capability=STOPS[line.part], parameters={_STOP_PARAMETER[line.part]: value})


def answer(goal: str, picture: Situation) -> DirectAnswer | None:
    """The answer to ``goal`` from ``picture``, or None: the planner takes it."""
    if _STOP.match(goal):
        return _stop(picture)
    if _WHOLE.match(goal):
        return DirectAnswer(reply=_overview(picture))
    if _HOW.match(goal):
        jobs = [s for s in picture.lines if s.part in POINTED_PARTS]
        if jobs:
            return DirectAnswer(
                reply="\n\n".join(filter(None, [_listed("Here is how it stands:", jobs), _unread(picture)]))
            )
        return None if picture.missing else DirectAnswer(reply="Nothing is running or waiting right now.")
    return None


def plan_of(direct: DirectAnswer, plain: Plan) -> Plan:
    """``plain`` (a reply-only plan) made to say or do ``direct``. A call is authorized and confirmed as any step."""
    reply = plain.tasks[-1]
    if direct.capability:
        step = TaskSpec(id="stop", capability=direct.capability, parameters=dict(direct.parameters))
        reply.depends_on = [step.id]  # what is said reports how the call ended
        plain.tasks.insert(0, step)
    else:
        reply.parameters["answer"] = direct.reply
    plain.metadata["planner"] = "situation"
    return plain


async def answer_for(service: SituationService, user_id: str, goal: str, request_id: str | None) -> DirectAnswer | None:
    """``answer`` with a fresh look; None while the feature is off or the message is something else."""
    if not (service.enabled and service.in_planner):
        return None
    if _WHOLE.match(goal):
        parts = frozenset(SituationPart)
    elif _STOP.match(goal):
        parts = POINTED_PARTS - {SituationPart.FAILURES} | {SituationPart.SCHEDULES}
    elif _HOW.match(goal):
        parts = POINTED_PARTS
    else:
        return None
    return answer(goal, await service.snapshot(user_id, parts, request_id=request_id))

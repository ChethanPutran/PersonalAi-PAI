"""The reply of a plan that was written as a script (PAI-ORCH-044, section 6.4).

What the script printed is the reply only if everything went well. After a failure the model writes it from the results,
because a script can print "copied" although the user said no.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pai.planning.models import TaskSpec
from pai.planning.schedule_checks import SCHEDULE_CAPABILITY_ID
from pai.planning.script.models import Printed, ScriptFailure
from pai.planning.script.parts import got_a_part, part_words
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.runner import ScriptRunner
from pai.planning.script.shell_names import KEEP_FILE
from pai_trace.tracer import get_tracer

#: A longer text is raw material for the reply.
MAX_SAID_CHARS = 4_000
#: Tools whose results are text about the world (pages, places): lines printed from them are notes, not an answer.
_PROSE_TOOLS = ("web.", "research.", "maps.")
#: The whole text is one address of a file on a device ("/data/data/.../photo.jpg").
_BARE_PATH = re.compile(r"(?:[A-Za-z]:)?[/\\]\S*[/\\]\S+")

_DOCUMENTS = re.compile(r"\bdocuments\b", re.IGNORECASE)
_SAYS_A_PLACE = re.compile(r"/\w|\b(?:server|laptop|desktop|phone|tablet|computer|device|folder|directory)\b", re.IGNORECASE)

_LINK = re.compile(r"\](?=[(\[])")  # [text](address) and [text][name], also of a picture
_LINK_TARGET = re.compile(r"^([ \t>]*\[[^\]\n]*\]):", re.MULTILINE)  # [name]: address
_TAG = re.compile(r"<(?=[a-zA-Z/!])")


class SaidAs(StrEnum):
    """What becomes of the text of a script (trace attribute ``script_reply``)."""

    REPLY = "reply"  # the user gets it as it is
    QUESTION = "question"  # the script asks; the answer is planned again
    MATERIAL = "material"  # the model writes the reply, from this text and the results
    NOTHING = "nothing"  # the model writes the reply from the results


@dataclass(frozen=True, slots=True)
class ScriptAnswer:
    """What the script said."""

    said_as: SaidAs
    text: str = ""
    question: str = ""


class RunOfScript(Protocol):
    """What is looked at of a plan that ran."""

    tool_tasks: list[TaskSpec]
    failed: list[str]
    handled: list[str]
    outcomes: dict[str, StepOutcome]


async def answer_of(script: ScriptRunner, run: RunOfScript, *, not_done: bool) -> ScriptAnswer:
    """What the script said, and what it is good for.

    ``not_done``: the outcome check found a step that worked and did not do what it should."""
    async with get_tracer().span("orchestrator.script_reply") as span:
        answer = _judged(script, run, await script.printed(run.outcomes), not_done)
        span.set_attribute("said_as", answer.said_as.value)
        span.set_attribute("chars", len(answer.text))
        return answer


def _judged(script: ScriptRunner, run: RunOfScript, said: Printed | ScriptFailure, not_done: bool) -> ScriptAnswer:
    gaps = {step for step, outcome in run.outcomes.items() if outcome.has_gaps}
    if run.failed or gaps.difference(run.handled) or not_done or not isinstance(said, Printed) or said.missing:
        return ScriptAnswer(SaidAs.NOTHING)
    if said.more is not None:  # the rest could not be written: the model answers from the results
        return ScriptAnswer(SaidAs.NOTHING)
    text = said.text.strip()
    if any(outcome.untrusted for outcome in run.outcomes.values()):
        text = without_links(text)
    if said.question:
        return ScriptAnswer(SaidAs.QUESTION, text[:MAX_SAID_CHARS], without_links(said.question))
    place = _place_of_documents(run.outcomes)
    if not text:
        return ScriptAnswer(SaidAs.MATERIAL, place) if place else ScriptAnswer(SaidAs.NOTHING)
    # The script had an answer to a failure, but it may have printed "copied" all the same: the results are told too.
    unsaid = (
        bool(run.handled)
        or _waits_for_approval(run.outcomes)
        or bool(parts_of(script, run.tool_tasks, run.outcomes))
    )
    if place and not _DOCUMENTS.search(text):
        unsaid = unsaid or _SAYS_A_PLACE.search(text) is not None  # where the script thought it puts the file
        text = f"{text}\n\n{place}"
    if unsaid or said.has_data or len(text) > MAX_SAID_CHARS or _reads_as_notes(text, run.outcomes):
        return ScriptAnswer(SaidAs.MATERIAL, text)
    return ScriptAnswer(SaidAs.REPLY, text)


def _reads_as_notes(text: str, outcomes: Mapping[str, StepOutcome]) -> bool:
    """Whether printed text is no reply: a bare file path, or several lines out of search or map results. A short single
    value, and the lines of a device listing (which must stay whole), are said as they are."""
    if _BARE_PATH.fullmatch(text):
        return True
    return "\n" in text and any(o.capability.startswith(_PROSE_TOOLS) for o in outcomes.values())


def _place_of_documents(outcomes: Mapping[str, StepOutcome]) -> str:
    """Where the user finds the files PAI keeps for them, empty when there are none."""
    kept = [
        without_links(str(output["name"]))
        for outcome in outcomes.values()
        if outcome.capability == KEEP_FILE
        for output in outcome.outputs()
        if isinstance(output, Mapping) and output.get("name")
    ]
    if not kept:
        return ""
    are, them = ("is", "it") if len(kept) == 1 else ("are", "them")
    return f"{', '.join(kept)} {are} in your Documents in PAI. Tell me if you want {them} on one of your devices."


def without_links(text: str) -> str:
    """The same text with links and pictures as plain text: an address in a file or page must not become a button."""
    return _TAG.sub("< ", _LINK_TARGET.sub(r"\1 :", _LINK.sub("] ", text)))


def _waits_for_approval(outcomes: Mapping[str, StepOutcome]) -> bool:
    """Whether a schedule was made that runs only when the user approves it, which the script could not know."""
    return any(
        isinstance(output, Mapping) and output.get("requires_consent") is True
        for outcome in outcomes.values()
        if outcome.capability == SCHEDULE_CAPABILITY_ID
        for output in outcome.outputs()
    )


def parts_of(
    script: ScriptRunner, tasks: Iterable[TaskSpec], outcomes: Mapping[str, StepOutcome]
) -> dict[str, str]:
    """The steps whose tool stopped before the end without having been told to, with how much they got.

    A count of such a result would be wrong, and what is not in it may still be there."""
    return {
        task.id: part_words(view, results)
        for task in tasks
        if task.id in outcomes
        for view, results in [(script.view_of(task.id), list(outcomes[task.id].outputs()))]
        if got_a_part(task.parameters, view, results)
    }

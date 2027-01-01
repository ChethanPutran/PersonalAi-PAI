"""What a script may do when it runs on a schedule and nobody is there to look (PAI-ORCH-045, 5.2).

The user approves the script once, before it runs. So everything that decides where something goes has to be known by
then: a path that is changed, a device, a recipient. What may come from a result is text that is saved or shown, and a
file that is only read, out of a listing. What the script wrote itself or takes from the clock counts as known.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import chain

from pai.planning.goal_decomposer import CONTENT_PARAMETERS
from pai.planning.models import TaskSpec
from pai.planning.script.table import makes_path, takes_file
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.effects import CapabilityEffect, effect_of

NOTIFICATION = "notifications.send"
#: Places in a script that call something, at most.
MAX_CALLS = 20
#: Tools of PAI that only work on the text they are given.
_TEXT_TOOLS = ("text.", "data.")
_NOTIFICATION_TEXTS = frozenset({"title", "message"})


class NotUnattended(ValueError):
    """The script does something that needs the user while it runs. The text is for the model."""

    def __init__(self, text: str, step: str) -> None:
        """``step``: the id of the call."""
        super().__init__(text)
        self.step = step


#: Step -> its parameter that is worked out when it runs -> the steps whose results it comes from.
Sources = Mapping[str, Mapping[str, frozenset[str]]]


def check_unattended(tasks: Sequence[TaskSpec], sources: Sources, names: Mapping[str, str]) -> None:
    """Raise ``NotUnattended`` for the first call that cannot be approved beforehand.

    Args:
        tasks: The steps of the script, in its order.
        sources: Where their open parameters come from.
        names: Step -> the tool as the script calls it.
    """
    if len(tasks) > MAX_CALLS:
        raise NotUnattended(f"what runs on a schedule may have at most {MAX_CALLS} calls", tasks[MAX_CALLS].id)
    for task in tasks:
        name, capability = names[task.id], task.capability or ""
        if capability in BOUND_PARAMETERS:
            raise NotUnattended(
                f"`{name}` needs the user's approval every time, and on a schedule nobody is there to give it. Leave it "
                "out and notify the user instead",
                task.id,
            )
        for parameter, steps in sources.get(task.id, {}).items():
            if steps and not _may_come_from_results(task, parameter):
                raise NotUnattended(
                    f"on a schedule `{name}` cannot take `{parameter}` from a result: the user approves it before it runs. "
                    "Write the value itself. Only a text to save, to summarize or to notify, and a file to read from a "
                    "listing, may come from a result",
                    task.id,
                )
    _keep_devices_apart(tasks, sources, names)


def _may_come_from_results(task: TaskSpec, parameter: str) -> bool:
    capability = task.capability or ""
    if capability.startswith(_TEXT_TOOLS) or CONTENT_PARAMETERS.get(capability) == parameter:
        return True
    if capability == NOTIFICATION:
        return parameter in _NOTIFICATION_TEXTS
    only_reads = effect_of(capability, task.parameters) is CapabilityEffect.READS
    return only_reads and takes_file(capability, parameter) and not makes_path(capability, parameter)


def _keep_devices_apart(tasks: Sequence[TaskSpec], sources: Sources, names: Mapping[str, str]) -> None:
    """Refuse to write on one device what came from another, also by way of a summary or a note.

    A notification may say it: the user reads it, and nothing is stored there."""
    data: dict[str, frozenset[str]] = {}  # step -> the devices whose data its result may hold
    kept: frozenset[str] = frozenset()  # the devices whose data PAI itself holds by now, in a note for example
    for task in tasks:
        capability, device = task.capability or "", task.preferred_device
        given = frozenset(
            chain.from_iterable(data.get(step, ()) for step in chain.from_iterable(sources.get(task.id, {}).values()))
        )
        reads = effect_of(capability, task.parameters) is CapabilityEffect.READS
        if not reads and capability != NOTIFICATION:
            if device is None:
                kept |= given
            elif given - {device}:
                raise NotUnattended(
                    f"on a schedule `{names[task.id]}` cannot write what came from another device. Notify the user instead, "
                    "or save it as a note",
                    task.id,
                )
        own = frozenset({device}) if device is not None else frozenset[str]()
        if device is None and reads and not capability.startswith(_TEXT_TOOLS):
            own = kept
        data[task.id] = given | own

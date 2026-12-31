"""Waits a plan needs but does not state (PAI-ORCH-034 7.9).

A step that reads a reference waits for its producer by itself. Two other waits are only words in the plan, and a model
leaves them out: a file one step makes and a later one uses by its path (take a photo, send it), and the last reply, which
reports on every step. Without them the steps start together: the photo is sent before it exists.

Only waits are added, never a step, a value or a permission, and never one that would make two steps wait for each other.
Pure: no model, no I/O.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable, Sequence

from pai.planning.artifacts import is_file_param, is_path_like_param
from pai.planning.goal_decomposer import CHAT_CAPABILITY_ID, CHAT_CAPABILITY_IDS
from pai.planning.models import TaskSpec

#: parameters that name the file a step makes, whatever the capability (``output_path`` is the newer spelling)
OUTPUT_PATH_PARAMETERS = frozenset({"output_path", "outputPath"})
#: capability -> its parameters that name the file it makes, where the name alone does not say so
WRITTEN_PATH_PARAMETERS: dict[str, frozenset[str]] = {
    "files.write": frozenset({"path"}),
    "files.copy": frozenset({"destination"}),
    "files.move": frozenset({"destination"}),
}


def _file_names(paths: Iterable[object]) -> set[str]:
    """File names (with an extension) of the paths. The name is compared and not the path, which one step may give in
    full and another by a folder word (``/storage/emulated/0/Download/photo.jpg``, ``downloads/photo.jpg``)."""
    names = {posixpath.basename(p.strip()).casefold() for p in paths if isinstance(p, str)}
    return {n for n in names if posixpath.splitext(n)[1]}


def _made(task: TaskSpec) -> set[str]:
    written = OUTPUT_PATH_PARAMETERS | WRITTEN_PATH_PARAMETERS.get(task.capability or "", frozenset())
    return _file_names(v for k, v in (task.parameters or {}).items() if k in written)


def _used(task: TaskSpec) -> set[str]:
    capability = task.capability
    return _file_names(
        value
        for name, given in (task.parameters or {}).items()
        if name not in OUTPUT_PATH_PARAMETERS
        and (is_path_like_param(capability, name) or is_file_param(capability, name))
        for value in (given if isinstance(given, list) else [given])
    )


def _waited_for(task: TaskSpec, by_id: dict[str, TaskSpec]) -> set[str]:
    """Every step ``task`` waits for, directly or through another."""
    seen: set[str] = set()
    stack = list(task.depends_on)
    while stack:
        step = stack.pop()
        if step not in seen and step in by_id:
            seen.add(step)
            stack.extend(by_id[step].depends_on)
    return seen


def link_made_files(tasks: Sequence[TaskSpec]) -> list[tuple[str, str]]:
    """Make each step that uses a file wait for the earlier step that makes it. The waits added: (step, waits for)."""
    by_id = {t.id: t for t in tasks}
    added: list[tuple[str, str]] = []
    for position, task in enumerate(tasks):
        used = _used(task)
        for maker in tasks[:position] if used else ():
            if not used & _made(maker) or maker.id in _waited_for(task, by_id) or task.id in _waited_for(maker, by_id):
                continue
            task.depends_on = [*task.depends_on, maker.id]
            added.append((task.id, maker.id))
    return added


def link_final_reply(tasks: Sequence[TaskSpec]) -> list[tuple[str, str]]:
    """Make the last reply wait for every tool step it does not wait for yet. The waits added: (step, waits for)."""
    replies = [t for t in tasks if t.capability == CHAT_CAPABILITY_ID]
    if not replies:
        return []
    reply, by_id = replies[-1], {t.id: t for t in tasks}
    tools = [t for t in tasks if t.capability not in CHAT_CAPABILITY_IDS]
    waited = _waited_for(reply, by_id)
    before_others = {step for t in tools for step in _waited_for(t, by_id)}
    missing = [t.id for t in tools if t.id not in waited and t.id not in before_others]
    reply.depends_on = [*reply.depends_on, *missing]
    return [(reply.id, step) for step in missing]

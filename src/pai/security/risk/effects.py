"""What a capability does to the world: only reads, changes something, or does something that is hard to undo.

One table in code, like the risk levels next to it, and never the word of a plugin or a model. Two questions are
answered from it (design PAI-ORCH-044, 5.4):

* :func:`effect_of`: can it be undone? Used to order the calls of a script and to group its approvals.
* :func:`safe_to_repeat`: may PAI run it again by itself when nobody knows whether it already ran (a timeout, a restart)?

A capability that is not in the table counts as hard to undo.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any


class CapabilityEffect(StrEnum):
    """What is left behind after a capability ran."""

    READS = "reads"
    CHANGES = "changes"
    HARD_TO_UNDO = "hard_to_undo"


_READS = (
    # files, repositories, containers, server health
    *(
        "files.list",
        "files.stat",
        "files.read",
        "files.read_many",
        "files.grep",
        "files.hash",
        "files.count",
        "files.grep_groups",
        "files.diff",
        "files.du",
    ),
    *("git.status", "git.branch", "git.log", "git.diff", "git.show"),
    *("docker.ps", "docker.stats", "docker.logs", "docker.inspect"),
    *("system.info", "system.cpu", "system.memory", "system.disk", "service.status", "process.list", "network.check"),
    # the device and what is on it
    *("device.info", "app.list", "clipboard.read", "notifications.read", "contacts.get", "contacts.search"),
    *("input.status", "computer.status", "computer.apps.list", "computer.apps.foreground"),
    # web and maps
    *("web.search", "web.search_news", "web.search_images", "web.search_places", "web.search_videos"),
    *("web.get_page_metadata", "web.resolve_url", "research.search_papers", "research.search_scholar"),
    *("maps.geocode", "maps.reverse_geocode", "maps.search_places", "maps.search_nearby", "maps.get_place_details"),
    *("maps.get_directions", "maps.get_route_options", "maps.calculate_eta", "maps.calculate_distance"),
    "maps.get_static_map",
    # the user's documents, notes, to-dos
    *("document.list", "document.read", "document.search", "document.parse", "document.extract_tables"),
    *("document.query_table", "document.ask", "document.summarize", "document.ocr", "image.describe"),
    *("notes.get", "notes.list", "notes.search", "notes.export", "todo.list", "situation.get"),
    # PAI itself
    *("chat.reply", "chat.ask", "plan.continue", "request.diagnose", "memory.search", "usage.get", "account.activity"),
    *("task.get", "task.list", "schedule.list", "watch.list", "watch.status", "agent.list", "agent.status"),
    *("device.list", "plugin.list", "capability.list", "transfer.status", "artifact.inspect"),
    # plain code, and the admin's test actions
    *("calc.eval", "data.select", "text.format", "text.render_list", "text.summarize", "time.now", "time.convert"),
    *("admin.test.echo", "admin.test.fail", "admin.test.sleep", "admin.test.stream"),
)

_CHANGES = (
    *("files.write", "files.copy", "files.mkdir", "files.archive", "files.extract"),
    *("transfer.send", "transfer.stage", "transfer.cancel", "artifact.create", "docker.start"),
    *("app.launch", "app.open", "computer.apps.launch", "browser.navigate", "clipboard.write", "flashlight.set"),
    *("notifications.send", "audio.play", "audio.speak", "audio.volume", "media.control"),
    *("input.start", "input.stop", "mouse.move", "mouse.scroll", "computer.scroll"),
    # They look at the person or the place, so they are never "just reading".
    *("camera.capture", "camera.record", "camera.stream", "screen.capture", "computer.observe", "location.get"),
    *("document.create", "document.write", "document.index", "document.unindex"),
    *("notes.create", "notes.update", "notes.tag", "notes.link", "notes.organize"),
    *("todo.add", "todo.update", "todo.complete", "todo.reopen"),
    *("task.create", "task.update", "task.cancel", "schedule.create", "watch.create", "watch.stop", "agent.cancel"),
)

_HARD_TO_UNDO = (
    *("files.delete", "files.move", "notes.delete", "todo.delete", "schedule.delete", "notifications.dismiss"),
    *("process.kill", "docker.stop", "docker.restart", "app.close"),
    # They can do anything, or reach others: a command, a key press, a click on "send", a form, an agent of its own.
    *("shell.exec", "keyboard.key", "keyboard.type", "mouse.click"),
    *("computer.click", "computer.key", "computer.long_press", "computer.swipe", "computer.type"),
    *("browser.book", "browser.fillForm", "browser.fill_form", "agent.start", "agent.message"),
    # They cost money every time.
    *("document.generate_audio", "document.generate_image", "document.generate_video"),
)

CAPABILITY_EFFECTS: dict[str, CapabilityEffect] = {
    **dict.fromkeys(_READS, CapabilityEffect.READS),
    **dict.fromkeys(_CHANGES, CapabilityEffect.CHANGES),
    **dict.fromkeys(_HARD_TO_UNDO, CapabilityEffect.HARD_TO_UNDO),
}

#: Undone or ignored easily, but the person notices when it happens twice.
_NOTICED_TWICE = frozenset({"notifications.send", "audio.play", "audio.speak", "media.control"})
_OVERWRITE = "overwrite"
_APPEND = "append"


def register_effect(capability: str, effect: CapabilityEffect) -> None:
    """Add a connected service's tool, from its reviewed connector file. An id that already has an effect keeps it."""
    known = CAPABILITY_EFFECTS.setdefault(capability, effect)
    if known is not effect:
        raise ValueError(f"{capability} already has the effect {known.value}")


def effect_of(capability: str, parameters: Mapping[str, Any] | None = None) -> CapabilityEffect:
    """What ``capability`` does when it is called with ``parameters``. Unknown = hard to undo."""
    effect = CAPABILITY_EFFECTS.get(capability, CapabilityEffect.HARD_TO_UNDO)
    if effect is CapabilityEffect.CHANGES and _may_be_on(parameters, _OVERWRITE):
        return CapabilityEffect.HARD_TO_UNDO  # what was there is gone
    return effect


def safe_to_repeat(capability: str, parameters: Mapping[str, Any] | None = None) -> bool:
    """Whether running it a second time is harmless when the first time may have worked."""
    effect = effect_of(capability, parameters)
    if effect is not CapabilityEffect.CHANGES:
        return effect is CapabilityEffect.READS
    return capability not in _NOTICED_TWICE and not _may_be_on(parameters, _APPEND)


def _may_be_on(parameters: Mapping[str, Any] | None, switch: str) -> bool:
    """A switch that is on, or whose value is only known later (a reference to a result)."""
    return (parameters or {}).get(switch) not in (None, False)

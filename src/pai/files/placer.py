"""Place a folder name the user wrote on a device, for the services that take a path (design PAI-PLG-015, 5.6).

``transfer.send``, ``watch.create`` and the live log channels receive a path as plain text and hand it to a device.
Each one calls :func:`place_path` at its entry point with the device that will read or write it, so "Downloads/report.pdf"
becomes the real absolute path there, and a name that cannot be placed stops with a plain message instead of a device
error. The placer itself is ``SecurityManager.place_device_path``; this module only defines its shape.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from pai.files.models import PathProblem, PathProblemCode, ResolvedPath

# (device_id, text) -> where that text points on that device, or why it cannot be placed.
PathPlacer = Callable[[str, str], Awaitable[ResolvedPath | PathProblem]]


class PathPlacementError(ValueError):
    """A path text could not be placed on its device. ``problem`` carries the stable code and the candidates."""

    def __init__(self, problem: PathProblem) -> None:
        super().__init__(problem.message)
        self.problem = problem


async def place_path(placer: PathPlacer | None, device_id: str, text: str, *, lenient: bool = False) -> str:
    """The absolute path ``text`` means on ``device_id``; ``text`` unchanged when there is no placer.

    A ``~`` path is left for the device to expand (it knows its own home), and an empty text is left to the caller's
    own "path is required" check. ``lenient`` is for a destination the device may legitimately read as relative to its
    own folder: a name that cannot be placed stays as written, and only an unusable path (``invalid``) is refused.
    """
    if placer is None or not text or text.startswith("~"):
        return text
    outcome = await placer(device_id, text)
    if isinstance(outcome, PathProblem):
        if lenient and outcome.code is not PathProblemCode.INVALID:
            return text
        raise PathPlacementError(outcome)
    return outcome.path

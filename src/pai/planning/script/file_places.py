"""Where a file that a script makes belongs (PAI-ORCH-047, section 6).

The user names a folder, or a device for the file: there. Only a name, or nothing: PAI's Documents, because a folder the
model thought of is one the user would have to look for. "On my server, find the logs and write a report" says where the
logs are and not where the report goes.

Decided by code from the words of the goal. The script is changed before it is checked, as with ``this_device``: a model
that writes ``server.open("/data/report.txt", "w")`` made no mistake, and a correction would cost a model call.
"""

from __future__ import annotations

import ast
import json
import posixpath
import re
from collections.abc import Callable, Iterable

from pai.documents.formats import check_creatable
from pai.documents.tables import TableError
from pai.planning.script.catalogue import DOCUMENT, ScriptCatalogue
from pai.planning.script.devices import ScriptDevice
from pai.planning.script.language import OPEN
from pai.planning.script.program import Program, open_mode
from pai.planning.script.reader import Reading, UsedCall, read_script
from pai.planning.script.shell_names import WRITE_FILE

_WRITE_MODE = "w"
_WORDS_OF_A_PLACE = 4  # "on my home server"
_MAKE_FOLDER = "files.mkdir"
#: The words a goal asks for a file with.
_MAKES = re.compile(
    r"\b(writ(?:e|es|ing)|sav(?:e|es|ing)|stor(?:e|es|ing)|creat(?:e|es|ing)|mak(?:e|es|ing)|put|export|keep)\b"
)
#: It changes a file that is there already, so that file says where.
_CHANGES = re.compile(
    r"\b(append\w*|add|edit\w*|updat\w+|chang\w+|replac\w+|overwrit\w+|fix\w*|correct\w*|insert\w*|set)\b"
)
#: The same place as before, or a place every computer has.
_KNOWN_PLACE = re.compile(
    r"\b(there|next to|beside|same (?:folder|place|directory)|home (?:folder|directory)|this (?:folder|device|phone|laptop"
    r"|computer|machine)|on here|downloads?|desktop|folders?|directory|pictures|music|videos)\b"
)
_PATH = re.compile(r"(?<![\w.])(?:~|\.{0,2})/[\w.-]+")
_CLAUSE = re.compile(r"[,;:]\s+|[.!?]\s+|\n+|\s+(?:and|then)\s+")
_KINDS = ("server", "laptop", "desktop", "phone", "tablet", "computer", "pc", "machine", "mobile")
_BEFORE_DEVICE = r"\b(?:on|to|onto|in|into|at)\s+(?:my|the|this|that|our|its)?\s*"


def _device_words(devices: Iterable[ScriptDevice]) -> re.Pattern[str]:
    names = {*_KINDS, *(word.casefold() for one in devices for word in (one.name, one.label, *one.other_names) if word)}
    every = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.compile(rf"{_BEFORE_DEVICE}(?:{every})(?!\w)")


def _clauses(text: str) -> list[str]:
    """The parts of a goal. A place in front of a part belongs to it: "On my server, create x.txt"."""
    parts: list[str] = []
    waiting = ""
    for part in _CLAUSE.split(text.casefold()):
        if not part.strip():
            continue
        if re.match(r"\s*(?:on|in|at)\b", part) and len(part.split()) <= _WORDS_OF_A_PLACE:
            waiting = f"{waiting} {part}"
            continue
        parts.append(f"{waiting} {part}".strip())
        waiting = ""
    return parts


def is_place_given(goal: str, devices: Iterable[ScriptDevice]) -> bool:
    """Whether the goal says where a file it asks for goes. When it cannot be told, it does."""
    device = _device_words(devices)
    asked = [part for part in _clauses(goal) if _MAKES.search(part)]
    if not asked or _CHANGES.search(goal.casefold()):
        return True
    return any(device.search(part) or _KNOWN_PLACE.search(part) or _PATH.search(part) for part in asked)


def kept_in_documents(
    text: str, program: Program, catalogue: ScriptCatalogue, goal: str, parse: Callable[[str], object]
) -> str:
    """The script with ``document.open`` for every new file that is only for the user and that the goal gives no place.

    ``parse`` checks the changed script; one that does not pass is not taken."""
    if not catalogue.is_tool(f"{DOCUMENT}.{OPEN}") or is_place_given(goal, catalogue.devices):
        return text
    reading = read_script(program, catalogue)
    moved = [call for call in reading.calls if _is_for_the_user(call, reading)]
    used = {call.device for call in reading.calls if call not in moved}
    if not moved or not used.issuperset(call.device for call in moved):
        return text  # a device the script does nothing else with was named for the file
    new: list[tuple[ast.expr, str]] = []
    for call in moved:
        if isinstance(call.node.func, ast.Attribute):
            new.append((call.node.func.value, DOCUMENT))
        if path := call.text("path"):
            new.append((call.arguments["path"], json.dumps(posixpath.basename(path), ensure_ascii=False)))
    changed = _replaced(text, new)
    for path in {path for call in moved if (path := call.text("path"))}:
        changed = changed.replace(path, posixpath.basename(path))  # where the script says where it is
    return changed if isinstance(parse(changed), Program) else text


def _is_for_the_user(call: UsedCall, reading: Reading) -> bool:
    """A new file no other call has to do with. One made by a schedule stays: nobody reads its answer."""
    opened, path = call.node.func, call.text("path")
    if call.capability != WRITE_FILE or call.scheduled or open_mode(call.node) != _WRITE_MODE:
        return False
    if not (isinstance(opened, ast.Attribute) and isinstance(opened.value, ast.Name)):
        return False
    if path is not None and not can_be_document(path):
        return False
    written = ast.dump(call.arguments["path"])
    for other in reading.calls:
        if other is call:
            continue
        if other.capability == _MAKE_FOLDER:
            return False
        if any(
            ast.dump(value) == written or (path and other.text(name) == path) for name, value in other.arguments.items()
        ):
            return False
    return True


def _replaced(text: str, new: Iterable[tuple[ast.expr, str]]) -> str:
    """The script with other words in the place of these expressions. One over several lines stays as it is."""
    lines = [line.encode() for line in text.split("\n")]
    for node, words in sorted(new, key=lambda one: (one[0].lineno, one[0].col_offset), reverse=True):
        if node.end_lineno == node.lineno:
            line = lines[node.lineno - 1]  # the places are counted in bytes
            lines[node.lineno - 1] = line[: node.col_offset] + words.encode() + line[node.end_col_offset :]
    return "\n".join(line.decode() for line in lines)


def can_be_document(path: str) -> bool:
    """Whether Documents takes a file with this name: never a program, a picture or a PDF."""
    extension = posixpath.splitext(path)[1].lstrip(".")
    try:
        check_creatable(extension)
    except TableError:
        return False
    return bool(extension)


def is_allowed(path: str, device: ScriptDevice) -> bool:
    """Whether the files tools of ``device`` may use ``path``. Nothing known about its folders: they decide."""
    plain = path.rstrip("/")
    return not device.allowed or any(
        plain == folder.rstrip("/") or plain.startswith(f"{folder.rstrip('/')}/") for folder in device.allowed
    )

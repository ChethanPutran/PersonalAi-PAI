"""Does a script use its tools the way the goal asks? (PAI-ORCH-044, section 4.5)

Runs after the language check and before anything is compiled. Every finding goes back to the model, all at once, with what
to write instead. The rules about files the user never named are the ones JSON plans have; they are called here.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from itertools import pairwise
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.files import DeviceFolders
from pai.planning.artifacts import is_path_like_param
from pai.planning.goal_decomposer import literal_parameter_problem, unnamed_targets
from pai.planning.large_values import CONTENT_PARAMETERS
from pai.planning.models import TaskSpec
from pai.planning.places import is_only_a_place
from pai.planning.script.catalogue import ScriptCatalogue, ScriptParameter
from pai.planning.script.file_places import is_allowed
from pai.planning.script.kinds import Kind, KindType
from pai.planning.script.language import ASK, OPEN, SCHEDULES
from pai.planning.script.loops import Loops
from pai.planning.script.models import ScriptIssue
from pai.planning.script.program import NameKind, Program, open_mode
from pai.planning.script.reader import Reading, UsedCall, read_script
from pai.planning.script.shell_names import CREATE_FILE, KEEP_FILE, OPENS_IN_AN_APP, READ_AT_MOST, READ_FILE, WRITE_FILE
from pai.planning.script.table import takes_file
from pai.planning.script.when import AT, TIME_EXAMPLES, is_time, other_form
from pai.planning.stage_first import only_reads
from pai.security.consent.binding import BOUND_PARAMETERS


class GoalWords(BaseModel):
    """What was said, to tell a value the user gave from one the model made up."""

    model_config = ConfigDict(frozen=True)

    goal: str
    conversation: str = ""
    found: str = Field(default="", description="Memory, attachments, results of an earlier stage")
    looked: bool = Field(default=False, description="The model read what the script before this one returned")
    folders: Mapping[str, DeviceFolders] = Field(default_factory=dict, description="Device id to its folders")
    used_devices: frozenset[str] = Field(default=frozenset(), description="Ids of devices earlier steps worked on")

    @property
    def said(self) -> str:
        """The goal and the conversation."""
        return f"{self.goal}\n{self.conversation}"


def check_tools(program: Program, catalogue: ScriptCatalogue, words: GoalWords) -> list[ScriptIssue]:
    """Check how a script that passed the language check uses its tools. Empty: everything fits."""
    checker = _ToolChecker(program, catalogue, words)
    checker.run()
    return sorted(checker.reading.issues, key=lambda issue: issue.line)


_DELETE = "files.delete"
_COPY = "files.copy"
_MOVE = "files.move"
_MAKE_FOLDER = "files.mkdir"
_SEND = "transfer.send"
_LIST = "files.list"
_SEARCH = "files.grep"
_GROUP = "files.grep_groups"
#: Not in a folder PAI may use, these fail on the device. A search or a listing may also get a folder.
_LOOKS_AT_PATH = frozenset({READ_FILE, _LIST, _SEARCH, _GROUP, "files.count", "files.stat", "files.hash"})
#: They take a text apart.
_TAKE_APART = frozenset({"split", "rsplit", "splitlines", "partition"})
_FINDS = frozenset({"re.findall", "re.finditer", "re.search", "re.match", "re.split"})
_DOCUMENTS = "document."
_KEEPS = frozenset({KEEP_FILE, "document.create", "document.write"})
_NAME = "name"  # of a listed file, without its folder
_STOP, _START, _RESTART = "docker.stop", "docker.start", "docker.restart"
_DEVICE_LIST = "device.list"
_CLIPBOARD_WRITE = "clipboard.write"
_SUMMARIZE = "text.summarize"
_LOOK_AT_IMAGE = "image.describe"
#: Text that is kept or shown to somebody. "Send that sentence to my phone" is not the sentence.
_KEPT_TEXT = {**CONTENT_PARAMETERS, "notifications.send": "message", _CLIPBOARD_WRITE: "text"}
#: A path here is one that exists already, so somebody has to have said it or a call has to have returned it.
_READS_PATH = {
    READ_FILE: ("path",),
    "files.hash": ("path",),
    "files.count": ("path",),
    "files.diff": ("a", "b"),
    _COPY: ("source",),
    _MOVE: ("source",),
}
#: Where the bare name of a listed file is no use.
_NEEDS_PATH = {**_READS_PATH, **dict.fromkeys((_SEND, _DELETE, "files.grep", "files.grep_groups", "files.stat"), ("path",))}
#: What is done to these must be a file somebody means, and no name the model thought of.
_MEANT_FILE = {_SEND: "path", _DELETE: "path", _COPY: "source", _MOVE: "source"}
#: A path here is made by the script.
_MAKES_PATH = {WRITE_FILE: "path", CREATE_FILE: "path", _MAKE_FOLDER: "path", _COPY: "dest", _MOVE: "dest"}

_NEW_FILE = "w"
#: "count the errors by kind", "which types of errors": one number for all of them is no answer.
_KIND_WORDS = re.compile(
    r"\b(?:by|per|for each|of each|each) (?:kind|type|category|class|sort)\b|\b(?:kinds|types|categories|sorts) of\b"
    r"|\bgroup(?:ed|s)?\b|\b(?:what|which|different|most common|most frequent) (?:\w+ )?(?:errors|warnings|problems)\b",
    re.IGNORECASE,
)
_CONTAINER_WORDS = re.compile(r"\bcontainers?\b", re.IGNORECASE)
_CONTAINER_LOGS = "docker.logs"
_LOG_WORDS = re.compile(r"\blogs?\b", re.IGNORECASE)
_ERROR_WORDS = re.compile(r"\b(errors?|warnings?|exceptions?|failures?|fail(?:ed|s)?|crash\w*|problems?)\b", re.IGNORECASE)
_PATH_IN_TEXT = re.compile(r"(?<![\w.~])/[\w./-]+")
_DEVICE_PATH = re.compile(r"(?:~|/[\w.-]+)/\S")
_NOT_A_GLOB = re.compile(r"[\^$\\|(]")
_HAS_WILDCARD = re.compile(r"[*?\[]")
_MOVE_WORDS = re.compile(r"\b(mov\w+|renam\w+|organi[sz]\w+|sort\w*|tid(?:y|ied|ying)|put|archiv\w+)\b", re.IGNORECASE)
_DELETE_WORDS = re.compile(
    r"\b(delet\w+|remov\w+|clean\w*|clear\w*|eras\w+|wip\w+|purg\w+|free up|get rid|throw away|trash)\b", re.IGNORECASE
)
_NEEDS = {
    KindType.TEXT: "text",
    KindType.WHOLE: "a whole number",
    KindType.NUMBER: "a number",
    KindType.TRUTH: "True or False",
    KindType.LIST: "a list",
}
#: What cannot become a value of this type. Everything else is left to the run.
_NEVER_FITS = {
    KindType.TEXT: {KindType.LIST, KindType.RECORD},
    KindType.WHOLE: {KindType.LIST, KindType.RECORD, KindType.TEXT, KindType.TRUTH, KindType.DATETIME},
    KindType.NUMBER: {KindType.LIST, KindType.RECORD, KindType.TEXT, KindType.TRUTH, KindType.DATETIME},
    KindType.TRUTH: {KindType.LIST, KindType.RECORD, KindType.TEXT, KindType.WHOLE, KindType.NUMBER},
    KindType.LIST: {KindType.RECORD, KindType.WHOLE, KindType.NUMBER, KindType.TRUTH},
}
_ENOUGH_LATER_WORK = 2  # calls that would be lost when an empty list stops the script


class _ToolChecker:
    """One run of the checks. Findings are added to ``reading.issues``."""

    def __init__(self, program: Program, catalogue: ScriptCatalogue, words: GoalWords) -> None:
        self._program = program
        self._catalogue = catalogue
        self._words = words
        self._said = words.said.casefold()
        self._goal_paths = [path.rstrip("./") for path in _PATH_IN_TEXT.findall(words.goal)]
        self.reading: Reading = read_script(program, catalogue)
        self._own = self.reading.calls[len(program.given) :]  # without those that stand for an earlier result
        self._made = {
            path.rstrip("/")
            for call in self.reading.calls
            if (path := call.text(_MAKES_PATH.get(call.capability, ""))) is not None
        }

    def run(self) -> None:
        """Run every check."""
        for call in self._own:
            self._check_required(call)
            self._check_types(call)
            self._check_written_values(call)
            self._check_paths(call)
            self._check_devices(call)
            if call.capability == _SUMMARIZE and "text" in call.arguments:
                self._check_not_the_goal(call.node, call.arguments["text"], "this is the user's question and no text")
                self._check_errors_of_a_log(call)
            if call.capability in OPENS_IN_AN_APP:
                self._check_opened_document(call)
            if call.capability.startswith(_DOCUMENTS):
                self._check_document(call)
            if self._words.looked:
                self._check_kept_text(call)
            if call.scheduled:
                self._check_scheduled(call)
        self._check_targets()
        self._check_folders_used()
        self._check_written_over()
        for node in ast.walk(self._program.tree):
            check = _NODE_CHECKS.get(type(node))
            if check is not None:
                check(self, node)
        self._check_unused_results()
        self._check_stop_then_start()
        self._check_whole_goal()
        self._check_container_log()
        self._check_kinds_of_errors()

    # -------------------------------------------------------------- arguments

    def _check_required(self, call: UsedCall) -> None:
        missing = [
            part.name for part in call.found.tool.parameters if part.required and part.name not in call.arguments
        ]
        if missing:
            self.reading.issue(call.node, f"`{call.name}` is missing {', '.join(missing)}")

    def _check_types(self, call: UsedCall) -> None:
        for parameter in call.found.tool.parameters:
            known = call.values.get(parameter.name)
            kind = known.kind if known is not None else None
            if kind is None:
                continue
            if parameter.is_device:
                if kind.type is not KindType.DEVICE:
                    others = ", ".join(device.name for device in self._catalogue.devices)
                    self.reading.issue(call.node, f"`{parameter.name}` is a device: {others}", "a folder goes in dest=")
                continue
            problem = self._type_problem(call, parameter, kind)
            if problem:
                self.reading.issue(call.node, f"`{call.name}`: `{parameter.name}` needs {problem}", _how_to_fit(kind))

    @staticmethod
    def _type_problem(call: UsedCall, parameter: ScriptParameter, kind: Kind) -> str:
        if parameter.value is None:
            # A place on the map, for example: text or one object. A list is never one of them.
            return "one value and not a list" if kind.type is KindType.LIST and parameter.one_value else ""
        is_file = kind.type is KindType.RECORD and takes_file(call.capability, parameter.target)
        if is_file or kind.type not in _NEVER_FITS.get(parameter.value.type, ()):
            return ""
        return _NEEDS[parameter.value.type]

    def _check_written_values(self, call: UsedCall) -> None:
        """Values that are certain, against the schema of the capability: an unknown choice, ``by_route="walking"``."""
        written: dict[str, Any] = {}  # Any: JSON values
        plain = [
            part
            for part in call.found.tool.parameters
            if not part.is_device and not part.inside and part.wording == "{}"
        ]
        for parameter in plain:
            node = call.arguments.get(parameter.name)
            text = call.text(parameter.name)
            if text is not None:
                written[parameter.target] = text
            elif isinstance(node, ast.Constant) and node.value is not None:
                written[parameter.target] = node.value
        schema = self._catalogue.schema(call.capability)
        later = set(schema.get("required") or ()) - written.keys()
        problem = literal_parameter_problem(call.capability, written, schema, given=later)
        if problem and not self.reading.has_issue_at(call.node):
            self.reading.issue(call.node, problem)

    # -------------------------------------------------------------- files

    def _check_paths(self, call: UsedCall) -> None:
        for name in _READS_PATH.get(call.capability, ()):
            self._check_read_path(call, call.text(name))
        for name in _NEEDS_PATH.get(call.capability, ()):
            self._check_only_the_name(call, name)
        made = call.text(_MAKES_PATH.get(call.capability, ""))
        if made is not None:
            self._check_path_of_goal(call, made)
        if call.capability in (_DELETE, _MOVE):
            path = call.text("path") or call.text("source")
            if path is not None and self._is_whole_folder(path):
                self.reading.issue(call.node, f"{path} is a whole folder of the user", "ask(...) what exactly is meant")
            elif path is not None and call.capability == _DELETE and is_only_a_place(path, self._words.goal):
                self.reading.issue(
                    call.node,
                    f"the goal gives {path} as the place of what to delete, and this deletes the whole folder",
                    "list it and delete only what is meant, by its path; when that can be several, ask(...) which",
                )
        if call.capability in (_COPY, _MOVE):
            self._check_copy(call)
        self._check_folder_of_other_device(call)
        self._check_guessed_name(call)
        if call.capability == _LOOK_AT_IMAGE and call.text("image") is not None:
            self.reading.issue(
                call.node,
                f"`{call.name}` takes the file a call returned, not a path",
                f"picture = laptop.screen.capture(); {call.name}(picture)",
            )
        pattern = call.text("pattern")
        if call.capability == _LIST and pattern and _NOT_A_GLOB.search(pattern):
            self.reading.issue(call.node, "`pattern` of ls is a simple one such as *.pdf, not a regular expression")

    def _is_whole_folder(self, path: str) -> bool:
        plain = path.rstrip("/")
        return plain in self._catalogue.folders() or plain.count("/") <= 1

    def _check_read_path(self, call: UsedCall, path: str | None) -> None:
        if path is None or self._check_path_of_goal(call, path):
            return
        plain = path.rstrip("/")
        name = posixpath.basename(plain).casefold()
        if not name or plain in self._made or plain in self._catalogue.folders() or name in self._all_words():
            return
        self.reading.issue(
            call.node,
            f"{path} is not in the goal and no call returned it",
            "find it with ls, or ask(...) the user when only they know",
        )

    def _all_words(self) -> str:
        return f"{self._said}\n{self._words.found.casefold()}"

    def _check_path_of_goal(self, call: UsedCall, path: str) -> bool:
        """The goal gives a whole path and the script uses another one with the same name. Returns whether it does."""
        plain = path.rstrip("/")
        if plain in self._made and call.capability not in _MAKES_PATH:
            return False
        same_name = [
            goal_path for goal_path in self._goal_paths if posixpath.basename(goal_path) == posixpath.basename(plain)
        ]
        # A copy keeps the name of its source, which the goal also gives: `unnamed_targets` looks at where it goes.
        if not plain.startswith("/") or not same_name or plain in same_name or call.capability in (_COPY, _MOVE):
            return False
        if any(plain.startswith(f"{goal_path}/") for goal_path in self._goal_paths):
            return False
        self.reading.issue(
            call.node, f"the goal says {same_name[0]} and not {path}", "use the path as the goal gives it"
        )
        return True

    def _check_copy(self, call: UsedCall) -> None:
        source, dest = call.text("source"), call.text("dest")
        tool = call.found.tool.name
        if dest is not None and self._catalogue.device(dest.partition(":")[0]) is not None and ":" in dest:
            self.reading.issue(
                call.node,
                f"`{tool}` works inside one device",
                f"to another device: {call.device}.send(path, to=phone, dest=...)",
            )
        elif source is not None and source == dest:
            self.reading.issue(call.node, f"`{tool}` would put the file where it already is")
        elif dest is not None and self._is_named_like_a_folder(dest) and self._takes_a_file(call, source):
            folder = dest.rstrip("/")
            self.reading.issue(
                call.node,
                f"`dest` is the whole path of the new file, and {dest} names a folder: the file would be called "
                f"{posixpath.basename(folder)}",
                f'end it with the name of the file: f"{folder}/{{file.name}}"',
            )

    def _is_named_like_a_folder(self, path: str) -> bool:
        """"Copy it to /data/backup": a folder, unless the goal says that the file is to be called that."""
        plain = path.rstrip("/")
        called = re.search(rf"\b(?:as|called|named)\s+{re.escape(plain)}(?![\w/.-])", self._words.said)
        return plain in self._catalogue.folders() or (not posixpath.splitext(plain)[1] and called is None)

    def _takes_a_file(self, call: UsedCall, source: str | None) -> bool:
        """Whether what is copied has a name of its own: a file with an ending, or an entry of a listing."""
        if source is not None:
            return bool(posixpath.splitext(source)[1])
        return self._from_a_listing(call, "source")

    def _from_a_listing(self, call: UsedCall, parameter: str) -> bool:
        known = call.values.get(parameter)
        return known is not None and any(
            other.capability == _LIST and other.node in known.calls for other in self.reading.calls
        )

    def _check_only_the_name(self, call: UsedCall, parameter: str) -> None:
        """``server.cat(file.name)``: no tool finds a listed file by its bare name (ISS-0540)."""
        given = call.arguments.get(parameter)
        if isinstance(given, ast.Attribute) and given.attr == _NAME and self._from_a_listing(call, parameter):
            self.reading.issue(
                call.node,
                f"`{ast.unparse(given)}` is only the name of the file, and `{call.name}` needs its path",
                f"use `{ast.unparse(given.value)}.path`",
            )

    def _check_document(self, call: UsedCall) -> None:
        """``document.read("/data/report.csv")``: those tools only know what was uploaded to PAI."""
        if call.found.tool.name == OPEN:
            return  # a new document: its name is the last part of the path
        path = next(
            (text for name in call.arguments if (text := call.text(name)) is not None and _DEVICE_PATH.match(text)), None
        )
        if path is not None:
            readers = self._catalogue.places("cat")
            self.reading.issue(
                call.node,
                f"{path} is a file on a device, and `{call.name}` only knows files that were uploaded to PAI",
                f"{readers[0].name if len(readers) == 1 else '<device>'}.cat(path) reads it; split its lines yourself",
            )

    def _check_opened_document(self, call: UsedCall) -> None:
        """``laptop.app.open(url=document.create(...).name)``: what is in PAI's Documents is not on the laptop."""
        kept = {one.node for one in self._own if one.capability in _KEEPS}
        if any(known.calls & kept for known in call.values.values()):
            self.reading.issue(
                call.node,
                f"PAI keeps that file in Documents, so it is not on {call.device or 'the device'} and no app there opens it",
                f'write it there instead: {call.device or "<device>"}.{OPEN}(path, "w").write(text), then open that path',
            )

    def _check_folder_of_other_device(self, call: UsedCall) -> None:
        """``laptop.cp(path, phone.documents)`` is a copy inside the laptop: nothing would reach the phone."""
        here = call.found.device
        if here is None:
            return
        for parameter in call.found.tool.parameters:
            known = call.values.get(parameter.name)
            if known is None or parameter.is_device or not is_path_like_param(call.capability, parameter.target):
                continue
            path = known.start
            if not path or _is_within(path, (*here.folders.values(), *here.allowed)):
                continue
            other = next((one for one in self._catalogue.devices if _is_within(path, one.folders.values())), None)
            if other is None:
                continue
            means_other = self._goal_names(other.name) and not self._goal_names(here.name)
            if means_other or not _is_within(path, self._goal_paths):  # the user may mean that path on this device
                is_target = call.capability in (_COPY, _MOVE) and parameter.name == "dest"
                send = f"to another device: {here.name}.send(path, to={other.name}, dest=...)"
                self.reading.issue(
                    call.node,
                    f"`{call.name}` works on the {here.name}, and `{parameter.name}` is a folder of the {other.name}",
                    send if is_target else f"call it on the {other.name}",
                )

    def _check_guessed_name(self, call: UsedCall) -> None:
        """"Copy the file to my laptop" names no file, so ``ls(pattern="file.txt")`` looks for one the model made up."""
        known = call.values.get(_MEANT_FILE.get(call.capability, ""))
        if known is None:
            return
        for listing in self.reading.calls:
            name = listing.text("pattern") if listing.capability == _LIST and listing.node in known.calls else None
            if name and not _HAS_WILDCARD.search(name) and name.casefold() not in self._all_words():
                self.reading.issue(
                    listing.node,
                    f"the goal doesn't name {name}",
                    "when it doesn't say which file, the whole script is ask(...)",
                )

    def _check_targets(self) -> None:
        """Nothing is deleted, moved, overwritten or sent that nobody named: the rule JSON plans have."""
        calls = {f"c{number}": call for number, call in enumerate(self._own, 1)}
        steps = [
            TaskSpec(
                id=label,
                name=call.name,
                capability=call.capability,
                parameters={
                    part.target: text
                    for part in call.found.tool.parameters
                    if not part.is_device and (text := call.text(part.name)) is not None
                },
            )
            for label, call in calls.items()
        ]
        for unnamed in unnamed_targets(
            steps,
            said=self._words.said,
            goal=self._words.goal,
            found=self._words.found,
            folders=self._words.folders,
        ):
            call = calls[unnamed.task_id]
            name = next(part.name for part in call.found.tool.parameters if part.target == unnamed.parameter)
            path = call.text(name) or ""
            if path.rstrip("/") in self._made and name not in _MAKES_PATH.values():
                continue  # the script itself made this file
            if not self.reading.has_issue_at(call.node):
                self.reading.issue(
                    call.node,
                    f"the goal doesn't name {path}",
                    "use the path it gives, a path ls returned, or ask(...) the user",
                )

    # -------------------------------------------------------------- devices

    def _check_devices(self, call: UsedCall) -> None:
        if not call.device:
            return
        for parameter in call.found.tool.parameters:
            known = call.values.get(parameter.name)
            kind = known.kind if known is not None else None
            if kind is None or not is_path_like_param(call.capability, parameter.target):
                continue
            if kind.device and kind.device != call.device:
                short = call.found.tool.name
                self.reading.issue(call.node, f"this file is on the {kind.device}", f"{kind.device}.{short}(...)")
        if call.capability == _SEND and call.text("to") == call.device:
            others = " or ".join(
                f"{one.name}.send(path, to={call.device})"
                for one in self._catalogue.devices
                if one.online and one.name != call.device
            )
            self.reading.issue(
                call.node,
                "`send` is called on the device that has the file, and `to` is another device",
                f"{others}; {call.device}.cp(...) copies on the same one",
            )

    # -------------------------------------------------------------- later

    def _check_scheduled(self, call: UsedCall) -> None:
        """Nobody is there to answer when it runs."""
        advice = "leave it out there and say so with print; do not do the same thing another way"
        if call.capability in BOUND_PARAMETERS:
            self.reading.issue(call.node, f"`{call.name}` asks the user every time, so it cannot be scheduled", advice)
            return
        if call.capability == WRITE_FILE:
            sources = self.reading.written.get(call.node, frozenset())
        elif call.capability == _CLIPBOARD_WRITE:
            sources = frozenset().union(*(known.calls for known in call.values.values()))
        else:
            return
        others = sorted({other.device for other in self.reading.calls if other.node in sources} - {call.device, ""})
        if others:
            self.reading.issue(
                call.node,
                f"this writes data of the {', '.join(others)} to the {call.device}: a copy to another device asks the "
                "user every time, so it cannot be scheduled",
                advice,
            )

    def _check_function(self, node: ast.FunctionDef) -> None:
        if not node.decorator_list:
            used = any(
                isinstance(other, ast.Name) and other.id == node.name and isinstance(other.ctx, ast.Load)
                for other in ast.walk(self._program.tree)
            )
            if not used:
                hint = "remove the `def` line and write its lines directly, so that they run now"
                self.reading.issue(node, f"`{node.name}` is never called", hint)
            return
        for decorator in node.decorator_list:
            self._check_when(decorator)
        if not any(call.function == node.name for call in self.reading.calls):
            self.reading.issue(node, f"`{node.name}` does nothing when its time comes", "phone.notify(title, message)")

    def _check_when(self, decorator: ast.expr) -> None:
        if not (
            isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Name) and decorator.func.id in SCHEDULES
        ):
            return
        name = decorator.func.id
        named = {keyword.arg: keyword.value for keyword in decorator.keywords}
        when = decorator.args[0] if decorator.args else named.get("when")
        known = self.reading.values.get(when) if when is not None else None
        text = known.text if known is not None else None
        # A time worked out from the clock is certain when the plan starts; one from a result is not.
        worked_out = name == AT and known is not None and text is None and not known.calls
        if not worked_out and not (text is not None and is_time(name, text)):
            self.reading.issue(
                decorator,
                f"@{name} needs a fixed time",
                (other_form(name, text) if text is not None else None)
                or f"{TIME_EXAMPLES[name]}. For work that runs now, remove the @{name} line and the `def` line and write "
                "the lines directly",
            )

    # -------------------------------------------------------------- values

    def _kind(self, node: ast.expr) -> Kind | None:
        known = self.reading.values.get(node)
        return known.kind if known is not None else None

    def _check_operation(self, node: ast.BinOp) -> None:
        kinds = [self._kind(side) for side in (node.left, node.right)]
        if isinstance(node.op, ast.Div) and any(kind is not None and kind.type is KindType.TEXT for kind in kinds):
            self.reading.issue(node, "`/` does not join paths, they are text", 'f"{folder}/name"')

    def _check_comparison(self, node: ast.Compare) -> None:
        sides = [node.left, *node.comparators]
        for (left, right), operator in zip(pairwise(sides), node.ops, strict=True):
            for side, other in ((left, right), (right, left)):
                self._check_side(node, side, other, operator)

    def _check_side(self, node: ast.Compare, side: ast.expr, other: ast.expr, operator: ast.cmpop) -> None:
        kind, other_kind = self._kind(side), self._kind(other)
        if kind is None:
            return
        if kind.type is KindType.DATETIME:
            if other_kind is not None and other_kind.type is KindType.TEXT:
                self.reading.issue(
                    node, "this is a datetime and not text", "compare it with datetime.now() - timedelta(days=2)"
                )
            return
        if not isinstance(operator, ast.Eq | ast.NotEq | ast.In | ast.NotIn):
            return
        for value in _written_texts(other):
            if kind.use_instead and isinstance(operator, ast.Eq | ast.NotEq):
                self.reading.issue(
                    node, f"this field is free text and never exactly {value!r}", f"use the field `{kind.use_instead}`"
                )
            elif kind.choices and value not in kind.choices:
                self.reading.issue(node, f"this field is one of {', '.join(kind.choices)}, never {value!r}")

    def _check_call_of_python(self, node: ast.Call) -> None:
        reference = self._program.references.get(node.func)
        if reference is not None and reference.kind is NameKind.LIBRARY:
            if reference.name in ("max", "min"):
                self._check_may_be_empty(node, reference.name)
            first = self._kind(node.args[0]) if node.args else None
            if reference.name == "datetime.fromisoformat" and first is not None and first.type is KindType.DATETIME:
                self.reading.issue(node, "this field is a datetime already", "use it as it is")
            if reference.name == "re.findall" and len(node.args) > 1 and _LOG_WORDS.search(self._words.goal):
                self._check_found_in_part(node, node.args[1])
        elif reference is not None and reference.name == ASK:
            self._check_not_the_goal(node, node.args[0], "the user asked this, so do not ask it back")
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "count":
            kind = self._kind(node.func.value)
            if kind is not None and kind.first_part_of_file:
                self._say_part_of_file(node, "count the lines with {}.grep_count(pattern, path)")

    def _check_found_in_part(self, node: ast.Call, text: ast.expr) -> None:
        """Every match in a log, looked for in the text ``cat`` gave. Also when the text went through a list."""
        known = self.reading.values.get(text)
        whole = {"head", "tail"}  # as much as the script asked for
        reads = [one for one in self.reading.calls if known is not None and one.node in known.calls]
        cut = {one.device for one in reads if one.capability == READ_FILE and not whole & one.arguments.keys()}
        if cut:
            instead = "find the lines with {0}.grep(pattern, path), or count them with {0}.grep_count(pattern, path)"
            self._say_part_of_file(node, instead, cut)

    def _check_not_the_goal(
        self, node: ast.Call, text: ast.expr, problem: str, hint: str = 'answer it yourself: print("...")'
    ) -> None:
        """The user's own question, handed back to them or to another model."""
        known = self.reading.values.get(text)
        if known is not None and known.text and _plain(known.text) == _plain(self._words.goal):
            self.reading.issue(node, problem, hint)

    def _check_kept_text(self, call: UsedCall) -> None:
        """A text that an earlier step produced was asked for, and the script writes the request in its place."""
        for parameter in call.found.tool.parameters:
            if parameter.target == _KEPT_TEXT.get(call.capability) and parameter.name in call.arguments:
                self._check_not_the_goal(
                    call.node,
                    call.arguments[parameter.name],
                    f"`{parameter.name}` is the request itself and not the text it is about",
                    "write the text you have read above, word for word",
                )

    def _check_folders_used(self) -> None:
        """A file is in a folder PAI may use, unless the user named the place."""
        for call in self._own:
            path, device = call.text("path"), call.found.device
            looks = call.capability in _LOOKS_AT_PATH
            if not looks and call.capability != WRITE_FILE:
                continue
            if path is None or device is None or self.reading.has_issue_at(call.node):
                continue
            if not self._is_named(path) and not is_allowed(path, device):
                self.reading.issue(
                    call.node,
                    f"PAI may not use files in {posixpath.dirname(path)} on {device.name}",
                    f"its folders there are {', '.join(device.allowed)}"
                    + (". Find the file there first: ls(folder, recursive=True)" if looks else ""),
                )

    def _is_named(self, path: str) -> bool:
        """Whether the user wrote this place."""
        return any(path.startswith(known) for known in self._goal_paths)

    def _wants_container_log(self) -> bool:
        """Whether the goal asks about the log of a container and names no file."""
        goal = self._words.goal
        return not self._goal_paths and bool(_CONTAINER_WORDS.search(goal) and _LOG_WORDS.search(goal))

    def _check_container_log(self) -> None:
        """What a container wrote is not a file: a script that looks for one finds nothing, or another log (ISS-0553).

        Like ``_check_kinds_of_errors``, it says this one thing to a script that only looks."""
        places = {device.name for device in self._catalogue.places(_CONTAINER_LOGS)}
        if not self._wants_container_log() or any(call.capability == _CONTAINER_LOGS for call in self._own):
            return
        looked = [call for call in self._own if call.capability in _LOOKS_AT_PATH and call.device in places]
        if not looked:
            return
        if all(call.capability in _LOOKS_AT_PATH for call in self._own):
            self.reading.issues.clear()
        device = looked[0].device
        self.reading.issue(
            looked[0].node,
            "the log of a container is not a file",
            f'{device}.docker.logs("the name of the container", tail=100) returns it; {device}.docker.ps() gives the '
            "names and images (a word of the user can be in either)",
        )

    def _check_kinds_of_errors(self) -> None:
        """The goal asks which errors there are and how often. Code that looks for the kinds itself has to guess what a
        line looks like, and ``cat`` gives it only the first part of a big log; ``grep_groups`` has counted all of them.

        A script that only looks is told this one thing: it can be one line, and a list of mistakes hides that."""
        goal = self._words.goal
        if self._wants_container_log() or not all(words.search(goal) for words in (_LOG_WORDS, _ERROR_WORDS, _KIND_WORDS)):
            return
        places = {device.name for device in self._catalogue.places("grep_groups")}
        problem = self._problem_with_kinds([call for call in self._own if call.device in places])
        if problem is None:
            return
        if all(call.capability in _LOOKS_AT_PATH for call in self._own):
            self.reading.issues.clear()
        call, node, text = problem
        self.reading.issue(
            node,
            text,
            f"the whole script can be {self._search_of_all(call)}: it searches every file there, however big, and gives "
            "each kind of line once with its exact number",
        )

    def _problem_with_kinds(self, calls: list[UsedCall]) -> tuple[UsedCall, ast.AST, str] | None:
        """Why the script does not find the kinds of errors: the call, the place in the script and the words."""
        for call in calls:
            if name := self._guessed_log(call):
                return call, call.node, f"nobody said that a file is called {name}"
        grouped = [call for call in calls if call.capability == _GROUP]
        if not grouped:
            reads = [call for call in calls if call.capability in (READ_FILE, _SEARCH)]
            text = "the goal asks for the kinds, and this does not tell them apart"
            return (reads[0], reads[0].node, text) if reads else None
        for call in grouped:
            path, device = call.text("path"), call.found.device
            if path is not None and device is not None and not is_allowed(path, device) and not self._is_named(path):
                folder = posixpath.dirname(path)
                return call, call.node, f"PAI may not use files in {folder} on {device.name}"
        apart = self._groups_taken_apart({call.node for call in grouped})
        text = "grep_groups has found and counted the kinds already, and taking its text apart loses the numbers"
        return (grouped[0], apart, text) if apart is not None else None

    def _search_of_all(self, call: UsedCall) -> str:
        """The line that groups the errors of all logs where ``call`` looks."""
        device = call.found.device
        known = [path for path in self._goal_paths if device is not None and is_allowed(path, device)]
        folder = f'"{known[0]}"' if known else "folder"
        if not known and device is not None and device.allowed:
            shown = next((name for name, path in device.folders.items() if path == device.allowed[0]), "")
            folder = f"{device.name}.{shown}" if shown else f'"{device.allowed[0]}"'
        return f'print({call.device}.grep_groups("error", {folder}, ignore_case=True))'

    def _guessed_log(self, call: UsedCall) -> str:
        """``PAI*.log`` of ``ls(folder, pattern="PAI*.log")`` for "the PAI logs": a word of the goal is no name of a
        file, and when there is none the answer would be that there are no errors. Empty when somebody said it."""
        pattern = call.text("pattern") or ""
        name = re.match(r"[*?]*([A-Za-z][\w-]*)[*?]*\.", pattern)
        if call.capability != _LIST or name is None:
            return ""
        said = re.search(rf"{re.escape(name[1])}[\w-]*[.*]", self._words.said, re.IGNORECASE)
        return "" if said else pattern

    def _groups_taken_apart(self, grouped: set[ast.Call]) -> ast.expr | None:
        """The text of ``grep_groups`` where the script splits it, searches it or goes through it."""
        for node in ast.walk(self._program.tree):
            match node:
                case ast.Call(func=ast.Attribute(value=value, attr=method)) if method in _TAKE_APART:
                    text = value
                case ast.Call(args=[_, value, *_]) if self._finds(node):
                    text = value
                case ast.For(iter=value) | ast.comprehension(iter=value):
                    text = value
                case _:
                    continue
            known = self.reading.values.get(text)
            is_text = known is not None and known.kind is not None and known.kind.type is KindType.TEXT
            if known is not None and is_text and known.calls & grouped:
                return text
        return None

    def _finds(self, node: ast.Call) -> bool:
        reference = self._program.references.get(node.func)
        return reference is not None and reference.kind is NameKind.LIBRARY and reference.name in _FINDS

    def _check_letters(self, node: ast.For | ast.comprehension) -> None:
        """``for line in server.cat(path)`` goes through the letters of the text."""
        known = self.reading.values.get(node.iter)
        if known is not None and known.calls and known.kind is not None and known.kind.type is KindType.TEXT:
            self.reading.issue(
                node.iter, "this is one text, so the loop goes through its letters", "text.splitlines() gives its lines"
            )

    def _check_written_over(self) -> None:
        """``for log in logs: open("report.txt", "w").write(...)`` keeps only what the last round wrote."""
        loops = Loops(self._program.tree)
        for call in self._own:
            path = call.text("path")
            if call.capability not in (WRITE_FILE, KEEP_FILE) or path is None or open_mode(call.node) != _NEW_FILE:
                continue
            if loops.is_written_over(call.node, call.arguments["path"]):
                self.reading.issue(
                    call.node,
                    f"every round of the loop writes {path} from the start again, so only the last one would be in it",
                    'collect the texts in a list in the loop, parts.append(f"{name}: {text}"), and write the file once '
                    'after it, with "\\n\\n".join(parts)',
                )

    def _check_errors_of_a_log(self, call: UsedCall) -> None:
        """The errors of a log are all over it, and ``cat`` of a big one returns its oldest lines."""
        text, goal = self.reading.values.get(call.arguments["text"]), self._words.goal
        if text is None or text.kind is None or not text.kind.first_part_of_file:
            return
        if not (_LOG_WORDS.search(goal) and _ERROR_WORDS.search(goal)):
            return
        read = {one.device for one in self.reading.calls if one.node in text.calls}
        search = "grep_groups" if self._catalogue.places("grep_groups") else "grep"
        places = [device.name for device in self._catalogue.places(search) if device.name in read]
        if places:
            self.reading.issue(
                call.node,
                f"this reads only the first {READ_AT_MOST // 1000} KB of a big log, and its errors are anywhere in it",
                f'found = {places[0]}.{search}("error", path, ignore_case=True), then '
                f'{call.name}(found) if found else "no errors"',
            )

    def _say_part_of_file(self, node: ast.AST, instead: str, of: set[str] | None = None) -> None:
        """``of``: the devices the text came from, when they are known."""
        places = [device for device in self._catalogue.places("grep") if of is None or device.name in of]
        if places:
            self.reading.issue(
                node,
                f"cat gives only the first {READ_AT_MOST // 1000} KB of a big file",
                instead.format(places[0].name if len(places) == 1 else "<device>"),
            )

    def _check_may_be_empty(self, node: ast.Call, name: str) -> None:
        """``max`` of nothing stops the script, and with it everything that should still happen."""
        known = self.reading.values.get(node.args[0]) if len(node.args) == 1 else None
        if known is None or not known.calls or any(keyword.arg == "default" for keyword in node.keywords):
            return
        if self._is_tested(node) or self._is_in_try(node):
            return
        end = self._program.spans[node][1]
        later = sum(self._program.spans[call.node][0] >= end for call in self.reading.calls)
        if later >= _ENOUGH_LATER_WORK:
            self.reading.issue(
                node,
                f"this list can be empty, and then {name} stops the script and the rest is lost",
                "test it with `if` first, or give default=None",
            )

    def _is_tested(self, node: ast.Call) -> bool:
        """Whether a name the list is made from is tested anywhere, or the list is read under an ``if``."""
        tests = [test.test for test in ast.walk(self._program.tree) if isinstance(test, ast.If | ast.IfExp)]
        tested = {name.id for test in tests for name in ast.walk(test) if isinstance(name, ast.Name)}
        return any(isinstance(name, ast.Name) and name.id in tested for name in ast.walk(node.args[0]))

    def _is_in_try(self, node: ast.AST) -> bool:
        first = self._program.spans[node][0]
        return any(
            self._program.spans[part][0] <= first < self._program.spans[part][1]
            for attempt in ast.walk(self._program.tree)
            if isinstance(attempt, ast.Try)
            for part in attempt.body
        )

    def _check_filter(self, node: ast.ListComp | ast.GeneratorExp) -> None:
        for generator in node.generators:
            kind = self._kind(generator.iter)
            if generator.ifs and kind is not None and kind.item is not None and kind.item.first_part_of_file:
                self._say_part_of_file(node, "pick the lines with {}.grep(pattern, path)")

    def _check_word_of_text(self, node: ast.Subscript) -> None:
        """``page.split()[2]``: nobody knows which word that will be."""
        call = node.value
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "split"
            and not call.args
            and isinstance(node.slice, ast.Constant)
        ):
            return
        kind = self._kind(call.func.value)
        if kind is not None and kind.type is KindType.TEXT and not kind.from_script:
            self.reading.issue(
                node, "the words of a found text are not in a fixed place", 'use extract(text, "what you need")'
            )

    # -------------------------------------------------------------- the whole script

    def _check_stop_then_start(self) -> None:
        """A restart in two steps asks twice, and the container stays down when only the second one is refused."""
        calls = {call.node: call for call in self._own}
        for node in ast.walk(self._program.tree):
            for block in (getattr(node, name, None) for name in ("body", "orelse", "finalbody")):
                if not isinstance(block, list):  # the body of a lambda is no list
                    continue
                acting = [line for line in block if any(part in calls for part in ast.walk(line))]
                for first, second in pairwise(acting):
                    stop, start = (
                        calls.get(line.value)
                        if isinstance(line, ast.Expr | ast.Assign) and isinstance(line.value, ast.Call)
                        else None
                        for line in (first, second)
                    )
                    if stop is not None and start is not None and self._is_restart(stop, start):
                        whole = f"{stop.device}.{_RESTART}"
                        self.reading.issue(stop.node, f"`{stop.name}` and then `{start.name}` is a restart", f"{whole}(...) does both")

    @staticmethod
    def _is_restart(stop: UsedCall, start: UsedCall) -> bool:
        stopped, started = stop.arguments.get("container"), start.arguments.get("container")
        return (
            (stop.capability, start.capability) == (_STOP, _START)
            and stop.device == start.device
            and stopped is not None
            and started is not None
            and ast.dump(stopped) == ast.dump(started)
        )

    def _check_unused_results(self) -> None:
        """A look nobody uses. A script that prints nothing is different: the reply is then written from all results.
        One that ends with ``more(...)`` shows them to the model, which then used them by reading."""
        if not self.reading.printed or self.reading.wants_more or self._words.looked:
            return
        loaded = {
            node.id
            for node in ast.walk(self._program.tree)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        }
        unused = set()
        for node in ast.walk(self._program.tree):
            if isinstance(node, ast.Expr):
                unused.add(node.value)
            elif isinstance(node, ast.Assign) and all(
                isinstance(target, ast.Name) and target.id not in loaded for target in node.targets
            ):
                unused.add(node.value)
        for call in self._own:
            if call.node in unused and only_reads(call.capability):
                self.reading.issue(
                    call.node, f"the result of `{call.name}` is never used", "print it, or leave the call out"
                )

    def _check_whole_goal(self) -> None:
        capabilities = {call.capability for call in self._own}
        if not capabilities or self.reading.asked:
            return
        line = self._program.tree.body[-1]
        if _DEVICE_LIST not in capabilities and not self.reading.wants_more:
            for device in self._catalogue.devices:
                used = device.name in self.reading.devices or device.id in self._words.used_devices
                if device.online and not used and self._goal_names(device.name):
                    self.reading.issue(line, f"the goal names the {device.name}, but the script never uses it")
        if _MOVE in capabilities and not _MOVE_WORDS.search(self._words.said):
            self.reading.issue(line, "the goal doesn't ask to move anything", "cp copies a file and keeps the original")
        if _DELETE in capabilities and not _DELETE_WORDS.search(self._words.said):
            self.reading.issue(line, "the goal doesn't ask to delete anything")

    def _goal_names(self, device: str) -> bool:
        """ "my phone", but not "my phone number"."""
        return re.search(rf"\bmy {re.escape(device)}\b(?! number)", self._words.goal, re.IGNORECASE) is not None


def _is_within(path: str, folders: Iterable[str]) -> bool:
    """Whether a path is one of the folders or inside one."""
    return any(f"{path.rstrip('/')}/".startswith(f"{folder.rstrip('/')}/") for folder in folders)


def _written_texts(node: ast.expr) -> Iterator[str]:
    """The texts of ``"exited"`` or ``("exited", "dead")``."""
    parts: Iterable[ast.expr] = node.elts if isinstance(node, ast.Tuple | ast.List | ast.Set) else (node,)
    for part in parts:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            yield part.value


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _how_to_fit(kind: Kind) -> str:
    if kind.type is KindType.LIST:
        return 'take one item, or make text of it: "\\n".join(...)'
    if kind.type is KindType.RECORD:
        return f"use one of its fields: {', '.join(kind.fields)}" if kind.fields else "use one of its fields"
    return ""


_NODE_CHECKS: dict[type[ast.AST], Callable[..., None]] = {
    ast.FunctionDef: _ToolChecker._check_function,
    ast.Compare: _ToolChecker._check_comparison,
    ast.BinOp: _ToolChecker._check_operation,
    ast.Call: _ToolChecker._check_call_of_python,
    ast.ListComp: _ToolChecker._check_filter,
    ast.GeneratorExp: _ToolChecker._check_filter,
    ast.Subscript: _ToolChecker._check_word_of_text,
    ast.For: _ToolChecker._check_letters,
    ast.comprehension: _ToolChecker._check_letters,
}

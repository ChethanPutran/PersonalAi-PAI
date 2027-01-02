"""Well-known tools under the names every model knows: ``ls``, ``cat``, ``docker.ps`` (PAI-ORCH-044, section 4.2).

A table and nothing else. Types, allowed values and result fields come from the capability itself; a row only says which
of them a script sees and under which name. ``tests/planning/script/test_script_catalogue.py`` compares every row with
the newest manifest, so a renamed field fails there.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ViewKind(StrEnum):
    """What a script gets from a call."""

    NOTHING = "nothing"
    VALUE = "value"
    RECORD = "record"
    RECORDS = "records"


class ResultView(BaseModel):
    """How the real result of a capability looks to a script."""

    model_config = ConfigDict(frozen=True)

    kind: ViewKind = ViewKind.NOTHING
    path: str = Field(default="", description='Where it is in the real result: "/items"')
    fields: tuple[str, ...] = Field(default=(), description="The fields of a record a script sees; empty: all")
    times: tuple[str, ...] = Field(default=(), description="Fields that become datetimes")
    full_path: bool = Field(default=False, description='Adds `path`: the folder of the call + "/" + `name`')
    cut_at: str = Field(default="", description="The field that says the result was cut, when it is not `truncated`")
    at_most: int = Field(
        default=0, description="Bytes one call asks for; `returned_bytes` and `size` of the result say if there was more"
    )
    largest_limit: int = Field(
        default=0, description="The largest `limit` the capability takes; who gives that wants everything"
    )
    all_at_once: bool = Field(
        default=False,
        description="The user's own things, and the result says how many there are: a call without a `limit` is given the "
        "largest one, because in Python it means all of them",
    )
    total_at: str = Field(
        default="",
        description="The same number over everything, of plugins that have it: used instead of `path`. It is a part only "
        "when `complete` is false",
    )
    note_at: str = Field(default="", description="The field with what a reader of the value has to know, put below it")


class Work(StrEnum):
    """Where a tool of the table works."""

    ON_A_DEVICE = "on_a_device"  # server.ls(...)
    FROM_A_DEVICE = "from_a_device"  # server.send(...): a tool of PAI itself that gets the device as a parameter
    ANYWHERE = "anywhere"  # summarize(...)


class ShellParameter(BaseModel):
    """A parameter of a tool as a script writes it."""

    model_config = ConfigDict(frozen=True)

    name: str
    capability_parameter: str = Field(default="", description="Empty: the same name")
    required: bool = True
    default: str = Field(default="None", description="Shown in the tool list for a parameter that may be left out")
    choices: tuple[str, ...] = Field(default=(), description="Fewer than the capability allows, to keep the list short")
    wording: str = Field(default="{}", description="The value is put into this text")
    inside: str = Field(default="", description="The value becomes this field of an object")
    is_device: bool = Field(default=False, description="The value is a device")

    @property
    def target(self) -> str:
        """The name of the parameter in the capability."""
        return self.capability_parameter or self.name


class ShellTool(BaseModel):
    """One row: a name of the script and the capability behind it."""

    model_config = ConfigDict(frozen=True)

    name: str
    capability: str
    parameters: tuple[ShellParameter, ...] = ()
    view: ResultView = ResultView()
    work: Work = Work.ON_A_DEVICE
    device_parameter: str = Field(default="", description="Gets the device of the call, for FROM_A_DEVICE")
    fixed: Mapping[str, Any] = Field(default_factory=dict, description="Parameters a script does not see")  # Any: JSON
    notes: Mapping[str, str] = Field(default_factory=dict, description="Result field -> unit or hint")
    states: Mapping[str, tuple[str, ...]] = Field(default_factory=dict, description="Result field -> its only values")
    free_text: Mapping[str, str] = Field(default_factory=dict, description="Result field -> the one to compare instead")
    hint: str = Field(default="", description="What the model has to know, in a few words")
    doing: str = Field(description="The title of the step. {name} is the value of a parameter")


def _need(name: str, target: str = "", **more: Any) -> ShellParameter:  # Any: fields of ShellParameter
    return ShellParameter(name=name, capability_parameter=target, **more)


def _may(name: str, target: str = "", **more: Any) -> ShellParameter:  # Any: fields of ShellParameter
    return ShellParameter(name=name, capability_parameter=target, required=False, **more)


_FILE_KINDS = {"kind": ("file", "dir")}
_CONTAINER = (_need("container"),)
#: Opening a file, a link or an app on a screen; ``url`` is the file or the link.
OPENS_IN_AN_APP = frozenset({"app.open", "app.launch"})
#: What a script gets of a file it reads without saying how much. Below the longest text a script may hold
#: (``security.script.max_value_chars``), and far below what the Files plugins refuse to read in one go.
READ_AT_MOST = 250_000
#: Matching lines one search may return. The plugin stops there (and at 28 KB of text) and says so.
MAX_MATCHES = 1000

_SEARCH = (
    _need("pattern"),
    _need("path"),
    _may("ignore_case", default="False"),
    _may("regex", default="False"),
)
_TEXT = ResultView(kind=ViewKind.VALUE, path="/text", cut_at="truncated")
#: The text of a file, for ``cat`` and for ``open(...).read()``.
FILE_TEXT = ResultView(kind=ViewKind.VALUE, path="/content", cut_at="truncated", at_most=READ_AT_MOST)

SHELL_TOOLS: tuple[ShellTool, ...] = (
    ShellTool(
        name="ls",
        capability="files.list",
        parameters=(
            _need("path"),
            _may("pattern"),
            _may("recursive", default="False"),
            _may("sort", choices=("name", "size", "modified")),
            _may("type", choices=("file", "dir")),
            _may("limit"),
        ),
        view=ResultView(
            kind=ViewKind.RECORDS,
            path="/items",
            fields=("name", "kind", "size", "modified"),
            times=("modified",),
            full_path=True,
            cut_at="truncated",
        ),
        notes={"size": "bytes"},
        states=_FILE_KINDS,
        hint='sort="size" is biggest first, "modified" newest first',
        doing="Listing {path}",
    ),
    ShellTool(
        name="du",
        capability="files.du",
        parameters=(_need("path"), _may("top", default="20")),
        view=ResultView(
            kind=ViewKind.RECORDS,
            path="/items",
            fields=("name", "kind", "size"),
            full_path=True,
            cut_at="truncated",
        ),
        notes={"size": "bytes"},
        states=_FILE_KINDS,
        hint="the biggest files and folders directly inside a folder, biggest first",
        doing="Measuring {path}",
    ),
    ShellTool(
        name="cat",
        capability="files.read",
        parameters=(_need("path"), _may("head"), _may("tail")),
        view=FILE_TEXT,
        hint=f"only the first {READ_AT_MOST // 1000} KB of a big file; tail=200 gives the last 200 lines, the newest of a "
        "log; to find something in it use grep",
        doing="Reading {path}",
    ),
    ShellTool(
        name="grep",
        capability="files.grep",
        parameters=_SEARCH,
        view=_TEXT,
        hint='one "file:line: text" per match',
        doing="Searching {path} for {pattern}",
    ),
    ShellTool(
        name="grep_groups",
        capability="files.grep_groups",
        parameters=_SEARCH,
        view=ResultView(kind=ViewKind.VALUE, path="/text", cut_at="truncated", note_at="note"),
        hint="text: each kind of matching line once, with its exact number, first and last time. Best for the errors of a "
        "log",
        doing="Grouping the lines with {pattern} in {path}",
    ),
    ShellTool(
        name="grep_count",
        capability="files.grep",
        parameters=_SEARCH,
        view=ResultView(kind=ViewKind.VALUE, path="/matches", cut_at="truncated", total_at="total_matches"),
        fixed={"max_matches": MAX_MATCHES},
        hint="how many lines match",
        doing="Counting {pattern} in {path}",
    ),
    ShellTool(
        name="wc",
        capability="files.count",
        parameters=(_need("path"),),
        view=ResultView(kind=ViewKind.RECORD, fields=("lines", "size")),
        notes={"size": "bytes"},
        hint="how long a file is",
        doing="Counting the lines of {path}",
    ),
    ShellTool(
        name="cp",
        capability="files.copy",
        parameters=(_need("source"), _need("dest", "destination")),
        hint="copy on the same device",
        doing="Copying {source} to {dest}",
    ),
    ShellTool(
        name="mv",
        capability="files.move",
        parameters=(_need("source"), _need("dest", "destination")),
        doing="Moving {source} to {dest}",
    ),
    ShellTool(
        name="rm",
        capability="files.delete",
        parameters=(_need("path"), _may("recursive", default="False")),
        hint="recursive=True for a folder with something in it",
        doing="Deleting {path}",
    ),
    ShellTool(name="mkdir", capability="files.mkdir", parameters=(_need("path"),), doing="Creating the folder {path}"),
    ShellTool(
        name="sha256sum",
        capability="files.hash",
        parameters=(_need("path"),),
        view=ResultView(kind=ViewKind.VALUE, path="/hash"),
        fixed={"algorithm": "sha256"},
        doing="Working out the checksum of {path}",
    ),
    ShellTool(
        name="diff",
        capability="files.diff",
        parameters=(_need("a", "path"), _need("b", "other")),
        view=ResultView(kind=ViewKind.VALUE, path="/diff", cut_at="diff_truncated"),
        hint="empty when they are the same",
        doing="Comparing {a} with {b}",
    ),
    ShellTool(
        name="ps",
        capability="process.list",
        parameters=(_may("sort", default='"memory"'), _may("limit", default="20"), _may("name")),
        view=ResultView(
            kind=ViewKind.RECORDS,
            path="/processes",
            fields=("pid", "name", "command", "user", "cpu_percent", "memory_mb"),
            cut_at="truncated",
        ),
        doing="Listing processes",
    ),
    ShellTool(name="kill", capability="process.kill", parameters=(_need("pid"),), doing="Stopping process {pid}"),
    ShellTool(
        name="df",
        capability="system.disk",
        view=ResultView(
            kind=ViewKind.RECORDS,
            path="/disks",
            fields=("mount", "total_gb", "used_gb", "free_gb", "used_percent"),
        ),
        doing="Checking disk space",
    ),
    ShellTool(
        name="free",
        capability="system.memory",
        view=ResultView(kind=ViewKind.RECORD, fields=("total_mb", "used_mb", "available_mb", "used_percent")),
        doing="Checking memory",
    ),
    ShellTool(
        name="uptime",
        capability="system.cpu",
        view=ResultView(kind=ViewKind.RECORD, fields=("load_1m", "load_5m", "load_15m", "usage_percent", "cores")),
        hint="how busy the processor is",
        doing="Checking the processor load",
    ),
    ShellTool(
        name="ping",
        capability="network.check",
        parameters=(_need("host"), _may("port")),
        view=ResultView(kind=ViewKind.RECORD, fields=("reachable", "latency_ms")),
        doing="Checking whether {host} answers",
    ),
    ShellTool(
        name="systemctl",
        capability="service.status",
        parameters=(_need("name"),),
        view=ResultView(kind=ViewKind.RECORD, fields=("active", "state", "since")),
        hint="the state of a service; it cannot start or stop one",
        doing="Checking the service {name}",
    ),
    ShellTool(
        name="docker.ps",
        capability="docker.ps",
        parameters=(_may("all", default="False"),),
        view=ResultView(
            kind=ViewKind.RECORDS, path="/containers", fields=("name", "image", "state", "status", "ports", "created")
        ),
        notes={"status": 'text like "Exited (1) 3 hours ago"'},
        states={"state": ("created", "running", "paused", "restarting", "exited", "dead")},
        free_text={"status": "state"},
        hint="all=True includes stopped ones; a word of the user can be in the name or in the image",
        doing="Listing containers",
    ),
    ShellTool(
        name="docker.logs",
        capability="docker.logs",
        parameters=(*_CONTAINER, _may("tail", default="100")),
        view=_TEXT,
        hint="what a container wrote, the last 100 lines",
        doing="Reading the log of {container}",
    ),
    ShellTool(
        name="docker.stats",
        capability="docker.stats",
        parameters=(_may("container"),),
        view=ResultView(
            kind=ViewKind.RECORDS, path="/containers", fields=("name", "cpu_percent", "memory_percent", "memory")
        ),
        notes={"memory": 'text like "120MiB / 2GiB"'},
        free_text={"memory": "memory_percent"},
        doing="Measuring containers",
    ),
    ShellTool(
        name="docker.inspect",
        capability="docker.inspect",
        parameters=_CONTAINER,
        view=ResultView(
            kind=ViewKind.RECORD,
            fields=(
                "image",
                "status",
                "running",
                "started_at",
                "exit_code",
                "restart_count",
                "health",
                "ports",
                "mounts",
            ),
        ),
        doing="Looking at the container {container}",
    ),
    ShellTool(
        name="docker.start",
        capability="docker.start",
        parameters=_CONTAINER,
        doing="Starting the container {container}",
    ),
    ShellTool(
        name="docker.stop", capability="docker.stop", parameters=_CONTAINER, doing="Stopping the container {container}"
    ),
    ShellTool(
        name="docker.restart",
        capability="docker.restart",
        parameters=_CONTAINER,
        doing="Restarting the container {container}",
    ),
    ShellTool(
        name="git.status",
        capability="git.status",
        parameters=(_need("path"),),
        view=_TEXT,
        doing="Checking the repository {path}",
    ),
    ShellTool(
        name="git.log",
        capability="git.log",
        parameters=(_need("path"), _may("limit", default="20"), _may("author"), _may("since")),
        view=ResultView(
            kind=ViewKind.RECORDS,
            path="/commits",
            fields=("hash", "author", "date", "subject"),
            times=("date",),
            cut_at="truncated",
        ),
        hint="newest first",
        doing="Reading the history of {path}",
    ),
    ShellTool(
        name="git.diff",
        capability="git.diff",
        parameters=(_need("path"), _may("ref")),
        view=_TEXT,
        hint="the uncommitted changes",
        doing="Reading the changes in {path}",
    ),
    ShellTool(
        name="git.show",
        capability="git.show",
        parameters=(_need("path"), _need("ref")),
        view=_TEXT,
        doing="Reading the commit {ref}",
    ),
    ShellTool(
        name="git.branch",
        capability="git.branch",
        parameters=(_need("path"),),
        view=ResultView(
            kind=ViewKind.RECORDS, path="/branches", fields=("name", "current", "commit"), cut_at="truncated"
        ),
        doing="Listing the branches of {path}",
    ),
    ShellTool(
        name="clipboard.read",
        capability="clipboard.read",
        view=ResultView(kind=ViewKind.VALUE, path="/text"),
        doing="Reading the clipboard",
    ),
    ShellTool(
        name="clipboard.write",
        capability="clipboard.write",
        parameters=(_need("text"),),
        doing="Copying text to the clipboard",
    ),
    ShellTool(
        name="notify",
        capability="notifications.send",
        parameters=(_need("title"), _need("message")),
        hint="show a notification on that device",
        doing="Notifying: {title}",
    ),
    ShellTool(
        name="send",
        capability="transfer.send",
        parameters=(_need("path"), _need("to", "to_device", is_device=True), _may("dest", "dest_path")),
        work=Work.FROM_A_DEVICE,
        device_parameter="from_device",
        hint="copy a file to ANOTHER device",
        doing="Sending {path} to {to}",
    ),
    ShellTool(
        name="watch",
        capability="watch.create",
        parameters=(_need("name"), _may("process", inside="cmdline_contains"), _may("log", inside="path")),
        work=Work.FROM_A_DEVICE,
        device_parameter="device",
        hint="tells the user when a running job finishes, fails or hangs; process = program name, log = its log file",
        doing="Watching {name}",
    ),
    ShellTool(
        name="summarize",
        capability="text.summarize",
        parameters=(_need("text"), _may("instruction")),
        view=ResultView(kind=ViewKind.VALUE, path="/text", cut_at="truncated", note_at="note"),
        work=Work.ANYWHERE,
        hint="summarize or rewrite a text with the AI",
        doing="Summarizing",
    ),
    ShellTool(
        name="extract",
        capability="text.summarize",
        parameters=(
            _need("text"),
            _need("what", "instruction", wording="Answer with this and nothing else, found in the text: {}"),
        ),
        view=_TEXT,
        work=Work.ANYWHERE,
        hint='only the fact asked for, found in a text by the AI, e.g. extract(page, "the version number")',
        doing="Looking for {what}",
    ),
    ShellTool(
        name="notes.create",
        capability="notes.create",
        parameters=(_need("title"), _need("body"), _may("tags")),
        view=ResultView(kind=ViewKind.RECORD, fields=("id", "title", "body")),
        work=Work.ANYWHERE,
        hint="save a note for the user",
        doing="Saving the note {title}",
    ),
)

#: What ``<device>.open`` stands for, by mode.
READ_FILE = "files.read"
WRITE_FILE = "files.write"
#: ``temp.open(..., "w")`` and ``temp.send``: a file PAI itself holds.
CREATE_FILE = "artifact.create"
#: ``document.open(..., "w")``: a file for the user, in PAI's Documents (``file_places.py``).
KEEP_FILE = "document.create"
SEND_FILE = "transfer.send"

#: Capabilities a script does not see, because plain Python or another name does it. An id or ``family.``
LEFT_OUT = (
    "chat.",
    "plan.",
    "calc.",
    "time.",
    "data.",
    "artifact.",
    "text.",
    "schedule.create",
    "transfer.stage",
    "files.write",
    "files.read_many",
)

#: Families that are named like something else in Python or in the language.
FAMILY_NAMES = {"computer": "screen_control", "input": "input_control"}

#: One line on each family, for the tools that are not described in the prompt.
FAMILIES = {
    "account": "recent plugin installs of the user",
    "agent": "background agents that work alone on a goal",
    "app": "open or close an app or a link on a phone or desktop",
    "audio": "speak text, play sound, change volume",
    "browser": "open a page in a real browser, fill in forms, book something",
    "camera": "take a photo or a video",
    "capability": "list what PAI can do",
    "contacts": "people, phone numbers, e-mail addresses",
    "device": "which devices are online; phone model, Android version, battery, storage",
    "document": "office files and PDFs the user UPLOADED to PAI (not files on a device)",
    "files": "pack or unpack an archive, details of one file",
    "flashlight": "phone torch",
    "image": "describe what is in a photo or screenshot",
    "input_control": "permission for keyboard and mouse control",
    "keyboard": "type on the desktop",
    "location": "where the phone is",
    "maps": "places, addresses, distance, directions, travel time",
    "media": "play, pause, next song",
    "memory": "what PAI remembers about the user",
    "mouse": "move and click on the desktop",
    "notes": "read, search, change or delete existing notes (creating one is always there)",
    "notifications": "read or clear the notifications of a desktop",
    "plugin": "installed plugins",
    "request": "why an earlier request failed",
    "research": "scientific papers",
    "schedule": "list or delete existing reminders (creating one is always there)",
    "screen": "take a screenshot of the desktop",
    "screen_control": "look at a screen and click, type, scroll there",
    "shell": "run one command line, when nothing else here can do it",
    "system": "name, system and processor of a server",
    "task": "earlier PAI tasks",
    "todo": "the user's to-do list",
    "transfer": "the state of a copy between devices, stop one",
    "usage": "the user's AI spending",
    "watch": "list or stop existing watches (creating one is always there)",
    "web": "search the web, title of a page",
}

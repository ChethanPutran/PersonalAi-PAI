"""File handles for task references (Phase 2 of design_docs/01_orchestration/dag_planner/task_references_design.md).

Some capabilities produce a FILE on a device (`camera.capture`, `camera.record`, `screen.capture`): their output holds
an absolute path that only that device can read. A later task may take the whole file as a reference:

    "path": {"$ref": {"task": "task_1"}}

The scheduler resolves it to the path on the SAME device (the consumer is pinned there; if it cannot run there the task
fails with `reference_needs_transfer`, cross-device copies are Phase 3). The model never sees or writes the path, and a
file reference is accepted only by parameters that are declared as files (`FILE_PARAMETERS`), so untrusted text can
never choose which file a plugin opens. Pure module: no I/O, no model calls.
"""

from __future__ import annotations

import mimetypes
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pai.planning.references import REF_KEY, _device_data

#: producer capability -> JSON pointer of the absolute path inside its output.
PRODUCERS: dict[str, str] = {
    "camera.capture": "/path",
    "camera.record": "/path",
    "screen.capture": "/path",
}

#: server-side producers: capability -> JSON pointer of the artifact id (`art_...`) in its output. The file is held by
#: the SERVER (device id "self"); a device task that takes it gets a copy through `transfer.send` (server -> device).
SERVER_PRODUCERS: dict[str, str] = {
    "artifact.create": "/file",
}
SERVER_DEVICE = "self"

#: listing producers: capability -> pointer of the list of names in its output. One ENTRY of the list (`/entries/0`) is a
#: file on the device that listed it (a name is resolved against the output's `path`). The names come from the device's
#: own folder, never from model text, and the consumer's device re-checks its folder rules on every path it opens.
LIST_PRODUCERS: dict[str, str] = {
    "files.list": "/entries",
}
#: the structured form of the same listing (PAI-ORCH-034 4.4): `items: [{name, kind, size, modified}]`, where each
#: `name` is exactly an entry name. Native Linux desktops (files 1.2.6) give `entries` as text and `items` as the list.
LIST_ITEMS_POINTER = "/items"

#: capabilities that return items picked out of their `items` input UNCHANGED (data.select, design PAI-ORCH-034 4.1).
#: A selected entry of a listing is still a file on the device that listed it: the scheduler accepts it only after
#: checking that the name really is one of that listing's names (never model text), and only for a file parameter.
SELECTORS = frozenset({"data.select"})
_SELECTED_ONE = re.compile(r"^/(?:first|items/(\d+))(/name)?$")
_SELECTED_ALL = re.compile(r"^/items/\*(/name)?$")
#: wording the planner looks for to give this mistake ONE targeted retry, then ask the user (see planner.create_plan).
LISTING_AS_FILES = "cannot take the listing"
_ENTRY = re.compile(r"^/entries/(\d+)$")
_ENTRY_FIELD = re.compile(r"^/entries/(\d+)/.+")
ALL_ENTRIES = re.compile(r"^/entries/\*$")
#: most files one `/entries/*` reference may hand to a list parameter (the device caps its own batch lower).
MAX_LISTED_FILES = 64
_ART_ID = re.compile(r"^art_[0-9a-f]{16}$")

#: consumer capability -> parameters that name a file ON THE EXECUTING DEVICE (and take nothing else from a reference).
FILE_PARAMETERS: dict[str, frozenset[str]] = {
    "files.read": frozenset({"path"}),
    "files.grep": frozenset({"path"}),
    "files.hash": frozenset({"path"}),
    "files.count": frozenset({"path"}),
    "files.grep_groups": frozenset({"path"}),
    "files.stat": frozenset({"path"}),
    "files.copy": frozenset({"source"}),
    "files.move": frozenset({"source"}),
    "image.describe": frozenset({"image"}),  # server-side too: staged on the server first, then sent to a vision model
    "transfer.send": frozenset({"path"}),  # only a SERVER producer's file (artifact.create); see file_reference_problem
    "artifact.inspect": frozenset({"file"}),  # server-side: the file is staged on the server first (transfer.stage)
}

#: consumer capability -> parameters that take a LIST of files on the executing device. They accept `/entries/*` of a
#: `files.list` (every entry of the listing, on the device that listed it) and nothing else from a reference.
ARRAY_FILE_PARAMETERS: dict[str, frozenset[str]] = {
    "files.read_many": frozenset({"paths"}),
}

#: parameter names that hold a path: a text reference may not fill them (only a file handle may).
PATH_LIKE_PARAMETERS = frozenset(
    {"path", "source", "destination", "src", "dest", "file", "filename", "directory", "dir", "other", "paths"}
)

#: Capability families whose `destination` / `source` / `file` ... parameters are places, people or other values, not
#: paths: a text reference may fill them (a maps route to `/results/0` of a place search is not a file mix-up).
NON_PATH_FAMILIES = ("maps.",)

FILE_REFS_KEY = "file_refs"  # spec.metadata: {param: device_id}, set by the scheduler, read by TaskManager
FILE_LIST_REFS_KEY = (
    "file_list_refs"  # spec.metadata: {param: device_id} of a LIST of files from a listing (never copied)
)


@dataclass(frozen=True)
class FileHandle:
    task: str  # spec id of the producing task
    capability: str
    device_id: str
    path: str  # device-local; never shown to the model, never traced
    name: str
    media_type: str

    def describe(self, param: str) -> dict[str, Any]:
        """Trace record: what the file is, never where it is."""
        return {
            "param": param,
            "from_task": self.task,
            "kind": "file",
            "name": self.name,
            "media_type": self.media_type,
        }


_declared: dict[str, frozenset[str]] = {}  # capability -> file parameters declared by manifests (`x-pai-kind: file`)


def register_file_params(capability: str, params: Any) -> None:
    names = frozenset(params)
    if names:
        _declared[capability] = _declared.get(capability, frozenset()) | names


def load_manifest(manifest: Any) -> int:
    """Register the parameters every capability of a plugin manifest declares as `x-pai-kind: file`."""
    n = 0
    for cap in getattr(manifest, "capabilities", None) or []:
        try:
            props = cap.parameters.properties or {}
            names = {
                k
                for k, spec in props.items()
                if getattr(spec, "pai_kind", None) == "file"
                or (getattr(spec, "model_extra", None) or {}).get("x-pai-kind") == "file"
            }
        except Exception as exc:  # noqa: BLE001 - a malformed manifest entry is skipped, not fatal
            logger.debug("skipping file-parameter scan of {}: {}", getattr(cap, "id", "?"), exc)
            continue
        if names:
            register_file_params(cap.id, names)
            n += 1
    return n


def reset() -> None:
    _declared.clear()


def is_path_like_param(capability: str | None, param: str) -> bool:
    """A parameter whose NAME says it holds a path (`destination`, `source`, `file` ...), unless the capability belongs
    to a family where those names mean something else (`maps.*`). Declared file parameters are checked separately."""
    return param in PATH_LIKE_PARAMETERS and not (capability or "").startswith(NON_PATH_FAMILIES)


# A result pointer or entry written INSIDE a path ("/data/logs/{first/name}", ".../{entry}"): a path is never filled
# from text, so the step would read a file literally named that (live tiers c_staged_largest_logs after data.select).
_PATH_PLACEHOLDER = re.compile(
    r"\{\s*(?:[\w.\-]*/[\w./\-]*|entry|entries|name|first|item|items|file|filename|path|result)\s*\}", re.I
)
TEMPLATED_PATH = "writes a placeholder inside a path"


def templated_path_problem(capability: str | None, param: str, value: Any) -> str | None:
    """Why a path-like parameter written as a template is refused, or None (the value has no placeholder)."""
    if not (is_path_like_param(capability, param) or is_file_param(capability, param)) or not isinstance(value, str):
        return None
    hit = _PATH_PLACEHOLDER.search(value)
    if hit is None:
        return None
    return (
        f"{param!r} {TEMPLATED_PATH} ({hit.group(0)!r}): nothing fills it, so the step would look for a file named "
        'exactly that. A file an earlier step chose is the WHOLE value: {"$ref": {"task": "<data.select id>", "path": '
        '"/first/name"}} (or a files.list entry), never text around it.'
    )


def is_file_param(capability: str | None, param: str) -> bool:
    cap = capability or ""
    return param in FILE_PARAMETERS.get(cap, ()) or param in _declared.get(cap, ())


def is_file_handle_reference(producer: str | None, consumer: str, param: str, pointer: str) -> bool:
    """The whole result (or its path field) of a file-making capability, given to a parameter that names a file. The
    scheduler turns it into the file's path, so its declared result type (an object) must not be compared with the
    parameter's type (text): live tier C `screenshot_describe_note_send` was rejected for `image` = screen.capture."""
    made_here = {**PRODUCERS, **SERVER_PRODUCERS}.get(producer or "")
    return made_here is not None and pointer in ("", made_here) and is_file_param(consumer, param)


def is_array_file_param(capability: str | None, param: str) -> bool:
    return param in ARRAY_FILE_PARAMETERS.get(capability or "", ())


#: They open what is already on the device, by a path or an address written in the plan.
_OPENERS = frozenset({"app.open", "browser.open", "files.open"})
_WRITE_ON_DEVICE = (
    " on the server, not on the device. To make a file and open it there: write it with files.write on that device, at a "
    "path you write in the plan, then open that same path, depending on the write"
)


def file_reference_problem(producer: str | None, consumer: str, param: str, pointer: str) -> str | None:
    """Plan-time check of one reference using only capability ids (the scheduler re-checks with the real result)."""
    if producer in LIST_PRODUCERS and ALL_ENTRIES.match(pointer or "") and is_array_file_param(consumer, param):
        return None  # every entry of a listing, for a parameter that takes a list of files
    if producer in LIST_PRODUCERS and _ENTRY.match(pointer or ""):
        if is_file_param(consumer, param):
            return None  # one entry of a listing is a file for a file parameter
        if not is_path_like_param(consumer, param):
            return None  # a plain text parameter reads the entry as text
        return f"{param!r} names a file, so it takes a file from an earlier task ({', '.join(sorted({*PRODUCERS, *SERVER_PRODUCERS}))}) or one entry of a files.list, not other text"
    field_of_entry = _ENTRY_FIELD.match(pointer or "")
    if (
        producer in LIST_PRODUCERS
        and field_of_entry
        and (is_file_param(consumer, param) or is_path_like_param(consumer, param))
    ):
        # `/entries/0/name`: the model's usual way to say "the name of the first entry". An entry IS the name (plain
        # text), it has no fields. Not the LISTING_AS_FILES wording: that one ends in a question, this one is fixable.
        n = field_of_entry.group(1)
        return (
            f"{param!r} of {consumer} reads {pointer!r}, but each entry of a {producer} is just a file name (text) with "
            f'no fields: write exactly {{"$ref": {{"task": "<id>", "path": "/entries/{n}"}}}}, the entry itself, with no '
            "field name after it. To make that entry the newest or the largest file, give the SAME listing `sort` "
            '("modified" or "size"), `pattern` (e.g. "*.log") and `limit` 1: its first entry is then the one you want'
        )
    if producer in LIST_PRODUCERS and (is_file_param(consumer, param) or is_path_like_param(consumer, param)):
        # The whole listing (or `*`, a details line ...) as a file parameter: the model's usual mistake is
        # files.read_many with paths = /entries (trace 6faad075). Say what works instead of the generic text.
        return (
            f"{param!r} of {consumer} {LISTING_AS_FILES} {pointer or '(the whole result)'!r} of a {producer}: a listing "
            'gives ONE file at a time ({"$ref": {"task": "<id>", "path": "/entries/0"}}, to a parameter '
            "that names one file; a parameter that takes a LIST of files, files.read_many paths, takes "
            '{"$ref": {"task": "<id>", "path": "/entries/*"}}). To search the files a listing chose '
            '("the errors in the 3 largest logs"), drop the listing and use ONE files.grep with glob, sort and '
            "max_files; otherwise write the paths in the plan"
        )
    path = PRODUCERS.get(producer or "", SERVER_PRODUCERS.get(producer or ""))
    if consumer == "transfer.send" and param == "path":
        if producer in SERVER_PRODUCERS and pointer in ("", SERVER_PRODUCERS[producer]):
            return None
        return (
            "'path' of transfer.send takes a file made by artifact.create (the whole task result), nothing else; write "
            "other paths in the plan. To send a photo or screenshot a device made: give the capture step its "
            "output path parameter (a path YOU write, e.g. pictures/photo.jpg), then write that same path in "
            "transfer.send `path` and make the transfer depend on the capture step"
        )
    if path is not None and pointer in ("", path):
        return (
            None
            if is_file_param(consumer, param)
            else f"{param!r} of {consumer} does not take a file, but {producer} produces one"
            + (_WRITE_ON_DEVICE if producer in SERVER_PRODUCERS and consumer in _OPENERS else "")
        )
    if is_file_param(consumer, param) or is_path_like_param(consumer, param):
        return f"{param!r} names a file, so it takes a file from an earlier task ({', '.join(sorted({*PRODUCERS, *SERVER_PRODUCERS}))}), not text"
    return None


def _unwrap(output: Any) -> Any:
    inner = _device_data(output)
    return output if inner is None else inner


def file_from_output(capability: str, output: Any, device_id: str | None, task: str) -> FileHandle | None:
    """A handle for a completed task's file output, or None when the capability does not produce one.

    A device answers `{"ok": true, "data": <what the plugin returned>}` (pai-device wraps every plugin result); the
    manifest's outputSchema describes the inside, so look there (Android answers without the envelope)."""
    output = _unwrap(output)
    server_pointer = SERVER_PRODUCERS.get(capability)
    if server_pointer and isinstance(output, Mapping):
        art = output.get(server_pointer.lstrip("/"))
        if not isinstance(art, str) or not _ART_ID.match(art):
            return None
        name = str(output.get("name") or "file")
        return FileHandle(
            task=task,
            capability=capability,
            device_id=SERVER_DEVICE,
            path=art,
            name=name,
            media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
        )
    if capability in LIST_PRODUCERS and device_id and isinstance(output, Mapping):
        base = output.get("path")
        if (
            isinstance(base, str)
            and base.startswith("/")
            and (
                isinstance(output.get(LIST_PRODUCERS[capability].lstrip("/")), list)
                or isinstance(output.get(LIST_ITEMS_POINTER.lstrip("/")), list)
            )
        ):
            return FileHandle(
                task=task,
                capability=capability,
                device_id=device_id,
                path=base,
                name=posixpath.basename(base) or "folder",
                media_type="inode/directory",
            )
        return None
    pointer = PRODUCERS.get(capability)
    if not pointer or not device_id or not isinstance(output, Mapping):
        return None
    path = output.get(pointer.lstrip("/"))
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    name = posixpath.basename(path) or "file"
    return FileHandle(
        task=task,
        capability=capability,
        device_id=device_id,
        path=path,
        name=name,
        media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
    )


def listing_entry_handle(handle: FileHandle, output: Any, pointer: str) -> FileHandle | None:
    """The file one `/entries/N` of a listing points at (same device), or None when it is not an entry of a listing."""
    m = _ENTRY.match(pointer or "")
    output = _unwrap(output)
    if handle.capability not in LIST_PRODUCERS or not m or not isinstance(output, Mapping):
        return None
    entries = output.get(LIST_PRODUCERS[handle.capability].lstrip("/"))
    idx = int(m.group(1))
    if not isinstance(entries, list) or idx >= len(entries) or not isinstance(entries[idx], str) or not entries[idx]:
        return None
    return _entry_file(handle, entries[idx])


def _entry_file(handle: FileHandle, name: str) -> FileHandle | None:
    """The file a listed name stands for, on the device that listed it (a relative name never leaves the folder)."""
    path = posixpath.normpath(name if name.startswith("/") else posixpath.join(handle.path, name))
    if not name.startswith("/") and not (path == handle.path or path.startswith(handle.path.rstrip("/") + "/")):
        return None  # a relative name never leaves the listed folder
    return FileHandle(
        task=handle.task,
        capability=handle.capability,
        device_id=handle.device_id,
        path=path,
        name=posixpath.basename(path) or "file",
        media_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
    )


def listing_names(output: Any) -> set[str]:
    """Every name a listing returned: its `entries` (when a list of names) and the `name` of each of its `items`."""
    output = _unwrap(output)
    if not isinstance(output, Mapping):
        return set()
    names: set[str] = set()
    entries = output.get("entries")
    if isinstance(entries, list):
        names |= {e for e in entries if isinstance(e, str) and e}
    items = output.get(LIST_ITEMS_POINTER.lstrip("/"))
    if isinstance(items, list):
        names |= {i["name"] for i in items if isinstance(i, Mapping) and isinstance(i.get("name"), str) and i["name"]}
    return names


def _selected_name(selection_output: Any, pointer: str) -> str | None:
    """The listed name a selection pointer reaches (`/first/name`, `/items/2`, ...), or None for anything else."""
    m = _SELECTED_ONE.match(pointer or "")
    if not m:
        return None
    selection_output = _unwrap(selection_output)
    if not isinstance(selection_output, Mapping):
        return None
    if m.group(1) is None:
        item = selection_output.get("first")
    else:
        items = selection_output.get("items")
        idx = int(m.group(1))
        item = items[idx] if isinstance(items, list) and idx < len(items) else None
    if m.group(2):  # /name of an object item
        item = item.get("name") if isinstance(item, Mapping) else None
    return item if isinstance(item, str) and item else None


def selected_entry_handle(
    listing: FileHandle, listing_output: Any, selection_output: Any, pointer: str
) -> FileHandle | None:
    """The file one selected entry of a listing points at (`/first/name` of a data.select over a files.list), or None.

    The name must be one the listing itself returned: selection never rewrites a value, and checking it here means no
    text from anywhere else (a model, a page) can become a file handle even if a selector misbehaved."""
    if listing.capability not in LIST_PRODUCERS:
        return None
    name = _selected_name(selection_output, pointer)
    if name is None or name not in listing_names(listing_output):
        return None
    return _entry_file(listing, name)


def selected_entry_handles(
    listing: FileHandle, listing_output: Any, selection_output: Any, pointer: str
) -> list[Any] | None:
    """Every selected entry as a file (`/items/*/name`), all or nothing, at most MAX_LISTED_FILES."""
    m = _SELECTED_ALL.match(pointer or "")
    selection_output = _unwrap(selection_output)
    if listing.capability not in LIST_PRODUCERS or not m or not isinstance(selection_output, Mapping):
        return None
    items = selection_output.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_LISTED_FILES:
        return None
    suffix = "/name" if m.group(1) else ""
    handles = [
        selected_entry_handle(listing, listing_output, selection_output, f"/items/{i}{suffix}")
        for i in range(len(items))
    ]
    return None if any(h is None for h in handles) else handles


def selection_listing_pointer(source_pointer: str, pointer: str) -> str | None:
    """The listing pointer a reference to a selection of that listing stands for, or None when it names no entry.

    `source_pointer` is what the selection read (`/entries`: plain names; `/items`: objects with a `name`). `/first`
    or `/items/N` of names, `/first/name` or `/items/N/name` of objects, is one entry (`/entries/N`); `/items/*`
    (`/items/*/name`) is every selected entry (`/entries/*`)."""
    wants_name = source_pointer == LIST_ITEMS_POINTER
    if source_pointer not in (LIST_PRODUCERS["files.list"], LIST_ITEMS_POINTER):
        return None
    one = _SELECTED_ONE.match(pointer or "")
    if one and bool(one.group(2)) == wants_name:
        return f"/entries/{one.group(1) or 0}"
    every = _SELECTED_ALL.match(pointer or "")
    if every and bool(every.group(1)) == wants_name:
        return "/entries/*"
    return None


def selected_reference_problem(
    source: str | None, source_pointer: str, consumer: str, param: str, pointer: str
) -> str | None:
    """Plan-time check of a reference to a data.select whose `items` came from `source` at `source_pointer`.

    A selection of a listing is checked as the listing would be (one selected name = one entry); anything else read
    from a selection is plain text, which a file or path parameter refuses."""
    if source in LIST_PRODUCERS:
        as_listing = selection_listing_pointer(source_pointer, pointer)
        if as_listing is not None:
            return file_reference_problem(source, consumer, param, as_listing)
        if (is_file_param(consumer, param) or is_path_like_param(consumer, param)) and source_pointer in (
            LIST_PRODUCERS[source],
            LIST_ITEMS_POINTER,
        ):
            if source_pointer == LIST_ITEMS_POINTER:
                return (
                    f"{param!r} of {consumer} names a file: from a data.select over the /items of a {source} it takes "
                    f'ONE selected name, exactly {{"$ref": {{"task": "<id>", "path": "/first/name"}}}} (or '
                    f"/items/N/name), not {pointer!r}"
                )
            return (
                f"{param!r} of {consumer} names a file: the data.select reads the /entries of a {source}, which are "
                'plain names, so a selected one is {"$ref": {"task": "<id>", "path": "/first"}} (or /items/N), not '
                f"{pointer!r}; to filter or sort by name, size or modified, give the data.select /items as its "
                "source and read /first/name"
            )
    return file_reference_problem("data.select", consumer, param, pointer)


def listing_entry_handles(handle: FileHandle, output: Any) -> list[Any] | None:
    """Every entry of a listing as a file on the device that listed it (`/entries/*`). All or nothing: None when ANY entry
    is not a usable name, or the listing is empty or longer than MAX_LISTED_FILES (never a partial list)."""
    output = _unwrap(output)
    if handle.capability not in LIST_PRODUCERS or not isinstance(output, Mapping):
        return None
    entries = output.get(LIST_PRODUCERS[handle.capability].lstrip("/"))
    if not isinstance(entries, list) or not entries or len(entries) > MAX_LISTED_FILES:
        return None
    handles = [listing_entry_handle(handle, output, f"/entries/{i}") for i in range(len(entries))]
    return None if any(h is None for h in handles) else handles


def is_file_ref_target(handle: FileHandle, pointer: str) -> bool:
    """A reference to the whole output, or to its path field, means the file itself."""
    return pointer in ("", PRODUCERS.get(handle.capability, SERVER_PRODUCERS.get(handle.capability, "")))


__all__ = [
    "ALL_ENTRIES",
    "ARRAY_FILE_PARAMETERS",
    "FILE_LIST_REFS_KEY",
    "FILE_PARAMETERS",
    "FILE_REFS_KEY",
    "LIST_ITEMS_POINTER",
    "LIST_PRODUCERS",
    "MAX_LISTED_FILES",
    "NON_PATH_FAMILIES",
    "PATH_LIKE_PARAMETERS",
    "PRODUCERS",
    "REF_KEY",
    "SELECTORS",
    "SERVER_DEVICE",
    "SERVER_PRODUCERS",
    "FileHandle",
    "file_from_output",
    "file_reference_problem",
    "is_array_file_param",
    "is_file_param",
    "is_file_ref_target",
    "is_path_like_param",
    "listing_entry_handle",
    "listing_entry_handles",
    "listing_names",
    "load_manifest",
    "register_file_params",
    "reset",
    "selected_entry_handle",
    "selected_entry_handles",
    "selected_reference_problem",
    "selection_listing_pointer",
]

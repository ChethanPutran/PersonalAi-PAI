"""File handles for task references (Phase 2 of docs/task-references-design.md).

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
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from pai.planning.references import REF_KEY

#: producer capability -> JSON pointer of the absolute path inside its output.
PRODUCERS: Dict[str, str] = {
    "camera.capture": "/path",
    "camera.record": "/path",
    "screen.capture": "/path",
}

#: consumer capability -> parameters that name a file ON THE EXECUTING DEVICE (and take nothing else from a reference).
FILE_PARAMETERS: Dict[str, frozenset] = {
    "files.read": frozenset({"path"}),
    "files.stat": frozenset({"path"}),
    "files.copy": frozenset({"source"}),
    "files.move": frozenset({"source"}),
}

#: parameter names that hold a path: a text reference may not fill them (only a file handle may).
PATH_LIKE_PARAMETERS = frozenset({"path", "source", "destination", "src", "dest", "file", "filename", "directory", "dir"})

FILE_REFS_KEY = "file_refs"      # spec.metadata: {param: device_id}, set by the scheduler, read by TaskManager


@dataclass(frozen=True)
class FileHandle:
    task: str                    # spec id of the producing task
    capability: str
    device_id: str
    path: str                    # device-local; never shown to the model, never traced
    name: str
    media_type: str

    def describe(self, param: str) -> Dict[str, Any]:
        """Trace record: what the file is, never where it is."""
        return {"param": param, "from_task": self.task, "kind": "file", "name": self.name, "media_type": self.media_type}


def is_file_param(capability: Optional[str], param: str) -> bool:
    return param in FILE_PARAMETERS.get(capability or "", ())


def file_from_output(capability: str, output: Any, device_id: Optional[str], task: str) -> Optional[FileHandle]:
    """A handle for a completed task's file output, or None when the capability does not produce one."""
    pointer = PRODUCERS.get(capability)
    if not pointer or not device_id or not isinstance(output, Mapping):
        return None
    path = output.get(pointer.lstrip("/"))
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    name = posixpath.basename(path) or "file"
    return FileHandle(task=task, capability=capability, device_id=device_id, path=path, name=name,
                      media_type=mimetypes.guess_type(name)[0] or "application/octet-stream")


def is_file_ref_target(handle: FileHandle, pointer: str) -> bool:
    """A reference to the whole output, or to its path field, means the file itself."""
    return pointer in ("", PRODUCERS.get(handle.capability, ""))


__all__ = ["FileHandle", "PRODUCERS", "FILE_PARAMETERS", "PATH_LIKE_PARAMETERS", "FILE_REFS_KEY", "REF_KEY",
           "is_file_param", "file_from_output", "is_file_ref_target"]
